// Hiredis, RESP2, one connection per worker. Count completed application
// operations, including all four commands of a limiter transaction as one.
#ifdef NDEBUG
#error assertions required
#endif
#include <assert.h>
#include <hiredis.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { LANES = 8, KEYS = 65536/LANES, OPS = 262144/LANES, WIDTH = 16 };
enum { SESSION, PROFILE, LISTING, LIMITER, CHURN, PACED };
static int flow, depth, port;
static unsigned seed;
static clockid_t cpu;
static pthread_barrier_t phase;
static uint64_t latency[LANES*OPS], start[LANES], finish[LANES];
static uint64_t cpu_start[LANES], cpu_end[LANES];
static int observed[LANES][OPS];

static uint64_t stamp(clockid_t clock) {
    struct timespec t;
    assert(!clock_gettime(clock, &t));
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}

static uint32_t draw(uint32_t *x) {
    *x ^= *x<<13;
    *x ^= *x>>17;
    *x ^= *x<<5;
    return *x;
}

static redisReply *next(redisContext *c, int type) {
    void *raw = NULL;
    assert(redisGetReply(c, &raw) == REDIS_OK && raw);
    redisReply *r = raw;
    if (r->type == REDIS_REPLY_ERROR) fprintf(stderr, "%s\n", r->str);
    assert(r->type == type);
    return r;
}

static void status(redisContext *c, const char *expected) {
    redisReply *r = next(c, REDIS_REPLY_STATUS);
    assert(!strcmp(r->str, expected));
    freeReplyObject(r);
}

static void bytes(int key, unsigned version, char *data) {
    memset(data, key^version, 128);
    memcpy(data, &key, sizeof key);
    memcpy(data+4, &version, sizeof version);
}

static void verify_blob(redisReply *r, int key, unsigned version) {
    char data[128];
    bytes(key, version, data);
    assert(r->type == REDIS_REPLY_STRING && r->len == sizeof data);
    assert(!memcmp(r->str, data, sizeof data));
}

static void verify_number(redisReply *r, unsigned n) {
    char word[16];
    int size = snprintf(word, sizeof word, "%u", n);
    assert(r->type == REDIS_REPLY_STRING && r->len == (size_t)size);
    assert(!memcmp(r->str, word, size));
}

typedef struct { int key; unsigned version; int write; } Request;

static void queue(redisContext *c, Request q, int stage) {
    int k = q.key;
    char data[128];
    if (flow == LIMITER) {
        assert(redisAppendCommand(c, "MULTI") == REDIS_OK);
        assert(redisAppendCommand(c, "INCR quota") == REDIS_OK);
        assert(redisAppendCommand(c, "EXPIRE quota 3600 NX") == REDIS_OK);
        assert(redisAppendCommand(c, "EXEC") == REDIS_OK);
    } else if (stage == 0) {
        bytes(k, 0, data);
        if (flow == PROFILE)
            assert(redisAppendCommand(c, "HSET u:%08d name %b views 0", k, data, sizeof data) == REDIS_OK);
        else
            assert(redisAppendCommand(c, "SET u:%08d %b EX 3600", k, data, sizeof data) == REDIS_OK);
    } else if (flow == PROFILE) {
        if (q.write)
            assert(redisAppendCommand(c, "HINCRBY u:%08d views 1", k) == REDIS_OK);
        else
            assert(redisAppendCommand(c, "HMGET u:%08d name views absent", k) == REDIS_OK);
    } else if (stage == 2) {
        assert(redisAppendCommand(c, "GET u:%08d", k) == REDIS_OK);
    } else if (flow == LISTING) {
        assert(redisAppendCommand(c, "MGET u:%08d u:%08d missing u:%08d u:%08d u:%08d u:%08d u:%08d",
                                  k,k+1,k+2,k+3,k+4,k+5,k) == REDIS_OK);
    } else if (q.write) {
        bytes(k, q.version, data);
        assert(redisAppendCommand(c, "SET u:%08d %b XX EX 3600 GET", k, data, sizeof data) == REDIS_OK);
    } else {
        assert(redisAppendCommand(c, "GETEX u:%08d EX 3600", k) == REDIS_OK);
    }
}

static void verify(redisContext *c, Request q, int stage, int lane, int index) {
    if (flow == LIMITER) {
        status(c, "OK");
        status(c, "QUEUED");
        status(c, "QUEUED");
        redisReply *r = next(c, REDIS_REPLY_ARRAY);
        assert(r->elements == 2 && r->element[0]->type == REDIS_REPLY_INTEGER);
        long long seq = r->element[0]->integer;
        assert(seq > 0 && seq <= LANES*OPS);
        assert(r->element[1]->type == REDIS_REPLY_INTEGER && r->element[1]->integer == (seq == 1));
        observed[lane][index] = (int)seq;
        freeReplyObject(r);
    } else if (flow == PROFILE && (stage == 0 || q.write)) {
        redisReply *r = next(c, REDIS_REPLY_INTEGER);
        assert(r->integer == (stage == 0 ? 2 : q.version));
        freeReplyObject(r);
    } else if (stage == 0) {
        status(c, "OK");
    } else if (flow == PROFILE) {
        redisReply *r = next(c, REDIS_REPLY_ARRAY);
        assert(r->elements == 3 && r->element[2]->type == REDIS_REPLY_NIL);
        verify_blob(r->element[0], q.key, 0);
        verify_number(r->element[1], q.version);
        freeReplyObject(r);
    } else if (flow == LISTING && stage == 1) {
        redisReply *r = next(c, REDIS_REPLY_ARRAY);
        assert(r->elements == 8 && r->element[2]->type == REDIS_REPLY_NIL);
        for (int j = 0; j < 6; j++) verify_blob(r->element[j+(j>=2)], q.key+j, 0);
        verify_blob(r->element[7], q.key, 0);
        freeReplyObject(r);
    } else {
        redisReply *r = next(c, REDIS_REPLY_STRING);
        verify_blob(r, q.key, q.version-q.write);
        freeReplyObject(r);
    }
}

// Each lane owns its sessions. Rotating a key is a pair of ordinary
// commands sent together. No cross-client atomicity is assumed.
enum { FILL, REFRESH, ABSENT, UPDATE, ROTATE, CHECK };
typedef struct { unsigned generation, revision, renewed; } Session;
typedef struct { int key, action; Session state; } Event;
static int population;

static void issue(redisContext *c, Event e) {
    unsigned g = e.state.generation;
    int k = e.key;
    if (e.action == REFRESH) {
        assert(redisAppendCommand(c, "GETEX session:%08d:%08u EX 3600", k, g) == REDIS_OK);
    } else if (e.action == ABSENT) {
        assert(redisAppendCommand(c, "GETEX session:%08d:%08u EX 3600", k, g+1) == REDIS_OK);
    } else if (e.action == CHECK) {
        assert(redisAppendCommand(c, "GET session:%08d:%08u", k, g) == REDIS_OK);
        assert(redisAppendCommand(c, "PTTL session:%08d:%08u", k, g) == REDIS_OK);
    } else {
        char data[128];
        bytes(k, e.state.revision, data);
        if (e.action == ROTATE)
            assert(redisAppendCommand(c, "DEL session:%08d:%08u", k, g-1) == REDIS_OK);
        const char *fmt = e.action == FILL ? "SET session:%08d:%08u %b NX EX 1800" :
                          e.action == UPDATE ? "SET session:%08d:%08u %b XX EX 3600 GET" :
                          "SET session:%08d:%08u %b NX EX 3600";
        assert(redisAppendCommand(c, fmt, k, g, data, sizeof data) == REDIS_OK);
    }
}

static void confirm(redisContext *c, Event e) {
    if (e.action == ROTATE || e.action == FILL) {
        if (e.action == ROTATE) {
            redisReply *r = next(c, REDIS_REPLY_INTEGER);
            assert(r->integer == 1);
            freeReplyObject(r);
        }
        status(c, "OK");
    } else if (e.action == ABSENT) {
        freeReplyObject(next(c, REDIS_REPLY_NIL));
    } else {
        redisReply *r = next(c, REDIS_REPLY_STRING);
        verify_blob(r, e.key, e.state.revision - (e.action == UPDATE));
        freeReplyObject(r);
        if (e.action == CHECK) {
            r = next(c, REDIS_REPLY_INTEGER);
            long long ttl = e.state.renewed ? 3600000 : 1800000;
            assert(r->integer > ttl-120000 && r->integer <= ttl);
            freeReplyObject(r);
        }
    }
}

static void churn(redisContext *c, int lane) {
    int count = population/LANES;
    Session *sessions = calloc(count, sizeof *sessions);
    assert(sessions);
    uint32_t rng = seed*LANES+lane+1;
    for (int stage = 0; stage < 3; stage++) {
        int n = stage == 1 ? OPS : count;
        int width = stage == 1 ? depth : WIDTH;
        pthread_barrier_wait(&phase);
        if (stage == 1) {
            cpu_start[lane] = stamp(cpu);
            start[lane] = stamp(CLOCK_MONOTONIC);
        }
        for (int i = 0; i < n; i += width) {
            uint64_t t = stamp(CLOCK_MONOTONIC);
            Event pending[WIDTH];
            for (int j = 0; j < width; j++) {
                int k = i+j, action = stage ? CHECK : FILL;
                if (stage == 1) {
                    int hot = draw(&rng)%5 != 0;
                    k = hot ? draw(&rng)%(count/8) : count/8+draw(&rng)%(count-count/8);
                    unsigned op = draw(&rng)%10;
                    action = op < 7 ? REFRESH : op == 7 ? ABSENT : op == 8 ? UPDATE : ROTATE;
                    if (action == ROTATE) sessions[k].generation++;
                    if (action == ROTATE || action == UPDATE) sessions[k].revision++;
                    if (action != ABSENT) sessions[k].renewed = 1;
                }
                pending[j] = (Event){lane*count+k, action, sessions[k]};
                issue(c, pending[j]);
            }
            for (int j = 0; j < width; j++) confirm(c, pending[j]);
            if (stage == 1) latency[(lane*OPS+i)/width] = stamp(CLOCK_MONOTONIC)-t;
        }
        if (stage == 1) {
            finish[lane] = stamp(CLOCK_MONOTONIC);
            cpu_end[lane] = stamp(cpu);
        }
    }
    free(sessions);
}

// Each lane replaces one expired generation every eight arrivals. Install
// deadlines only after loading all keys. Use a distinct generation so a
// refill cannot reclaim the expired record by touching that same key.
enum { MAX_ARRIVALS = 8*OPS };
static int arrivals, expires;
static uint64_t epoch, wall, rate;
static uint64_t total[LANES*MAX_ARRIVALS], service[LANES*MAX_ARRIVALS], lag[LANES*MAX_ARRIVALS];

static uint64_t offset(int lane, int i) {
    return (i*LANES+lane)*1000000000ULL/rate;
}

static void paced(redisContext *c, int lane) {
    int count = population/LANES;
    Session *sessions = calloc(count, sizeof *sessions);
    assert(sessions);
    uint32_t rng = seed*LANES+lane+1;
    int first = lane*count;
    for (int i = 0; i < count; i += WIDTH) {
        for (int j = i; j < i+WIDTH; j++)
            issue(c, (Event){first+j, FILL, sessions[j]});
        for (int j = i; j < i+WIDTH; j++) status(c, "OK");
    }
    pthread_barrier_wait(&phase);
    if (!lane) {
        epoch = stamp(CLOCK_MONOTONIC)+3000000000ULL;
        wall = stamp(CLOCK_REALTIME)+3000000000ULL;
    }
    pthread_barrier_wait(&phase);
    for (int i = 0; i < expires; i += WIDTH) {
        for (int j = i; j < i+WIDTH; j++) {
            // Give the server 50 ms between expiry and scheduled refill.
            uint64_t ms = (wall+offset(lane,j*8))/1000000-50;
            assert(redisAppendCommand(c, "PEXPIREAT session:%08d:%08u %lld",
                                      first+j, 0u, (long long)ms) == REDIS_OK);
        }
        for (int j = 0; j < WIDTH; j++) {
            redisReply *r = next(c, REDIS_REPLY_INTEGER);
            assert(r->integer == 1);
            freeReplyObject(r);
        }
    }
    pthread_barrier_wait(&phase);
    assert(stamp(CLOCK_MONOTONIC)+100000000 < epoch);
    start[lane] = epoch;
    for (int i = 0; i < arrivals; i++) {
        uint64_t due = epoch+offset(lane,i);
        if (stamp(CLOCK_MONOTONIC) < due) {
            struct timespec ts = {due/1000000000, due%1000000000};
            assert(!clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL));
        }
        if (!i) cpu_start[lane] = stamp(cpu);
        uint64_t sent = stamp(CLOCK_MONOTONIC);
        int k, action;
        if (i%8 == 0) {
            k = i/8;
            sessions[k].generation = 1;
            sessions[k].revision = 1;
            action = FILL;
        } else {
            int hot = draw(&rng)%5 != 0;
            int active = count-expires;
            k = expires+(hot ? draw(&rng)%(active/8) :
                         active/8+draw(&rng)%(active-active/8));
            unsigned op = draw(&rng)%7;
            action = op < 5 ? REFRESH : op == 5 ? ABSENT : UPDATE;
            if (action == UPDATE) sessions[k].revision++;
            if (action != ABSENT) sessions[k].renewed = 1;
        }
        Event e = {first+k, action, sessions[k]};
        issue(c,e);
        confirm(c,e);
        uint64_t end = stamp(CLOCK_MONOTONIC);
        int pos = lane*arrivals+i;
        total[pos] = end-due;
        lag[pos] = sent-due;
        service[pos] = end-sent;
    }
    finish[lane] = stamp(CLOCK_MONOTONIC);
    cpu_end[lane] = stamp(cpu);
    pthread_barrier_wait(&phase);
    for (int i = 0; i < count; i += WIDTH) {
        for (int j = i; j < i+WIDTH; j++) {
            if (j < expires)
                assert(redisAppendCommand(c,"GET session:%08d:%08u",first+j,0u) == REDIS_OK);
            issue(c, (Event){first+j, CHECK, sessions[j]});
        }
        for (int j = i; j < i+WIDTH; j++) {
            if (j < expires) freeReplyObject(next(c, REDIS_REPLY_NIL));
            confirm(c, (Event){first+j, CHECK, sessions[j]});
        }
    }
    pthread_barrier_wait(&phase);
    if (!lane) {
        redisReply *r = redisCommand(c, "DBSIZE");
        assert(r && r->type == REDIS_REPLY_INTEGER && r->integer == population);
        freeReplyObject(r);
        r = redisCommand(c, "INFO stats");
        assert(r && r->type == REDIS_REPLY_STRING);
        assert(strstr(r->str, "\r\nevicted_keys:0\r\n"));
        char expected[64];
        snprintf(expected, sizeof expected, "\r\nexpired_keys:%d\r\n", expires*LANES);
        assert(strstr(r->str, expected));
        freeReplyObject(r);
    }
    free(sessions);
}

static void *run(void *ptr) {
    int lane = *(int *)ptr;
    struct timeval timeout = {5, 0};
    redisContext *c = redisConnectWithTimeout("127.0.0.1", port, timeout);
    assert(c && !c->err && redisSetTimeout(c, timeout) == REDIS_OK);
    if (flow >= CHURN) {
        if (flow == PACED) paced(c, lane);
        else churn(c, lane);
        redisFree(c);
        return NULL;
    }
    unsigned version[KEYS] = {0};
    uint32_t rng = seed*LANES+lane+1;
    for (int stage = 0; stage < 3; stage++) {
        int n = stage == 1 ? OPS : flow == LIMITER ? 0 : KEYS;
        int width = stage == 1 ? depth : WIDTH;
        pthread_barrier_wait(&phase);
        if (stage == 1) {
            cpu_start[lane] = stamp(cpu);
            start[lane] = stamp(CLOCK_MONOTONIC);
        }
        for (int i = 0; i < n; i += width) {
            uint64_t t = stamp(CLOCK_MONOTONIC);
            Request pending[WIDTH];
            for (int j = 0; j < width; j++) {
                int k = i+j, write = 0;
                if (stage == 1) {
                    k = draw(&rng)%(flow == LISTING ? KEYS-5 : KEYS);
                    write = (flow == PROFILE || flow == SESSION) && draw(&rng)%5 == 0;
                    version[k] += write;
                }
                pending[j] = (Request){lane*KEYS+k, version[k], write};
                queue(c, pending[j], stage);
            }
            for (int j = 0; j < width; j++) verify(c, pending[j], stage, lane, i+j);
            if (stage == 1) latency[(lane*OPS+i)/width] = stamp(CLOCK_MONOTONIC)-t;
        }
        if (stage == 1) {
            finish[lane] = stamp(CLOCK_MONOTONIC);
            cpu_end[lane] = stamp(cpu);
        }
    }
    redisFree(c);
    return NULL;
}

static int compare(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return (x>y)-(x<y);
}

int main(int argc, char **argv) {
    assert(argc >= 6 && argc <= 9);
    port = atoi(argv[1]);
    flow = atoi(argv[2]);
    depth = atoi(argv[3]);
    seed = atoi(argv[4]);
    assert(argc == (flow == PACED ? 9 : flow == CHURN ? 7 : 6));
    if (flow >= CHURN) {
        population = atoi(argv[6]);
        assert(population > 0 && population <= 2097152 && population%(LANES*WIDTH) == 0);
    }
    assert(flow >= SESSION && flow <= PACED && (depth == 1 || depth == WIDTH));
    if (flow == PACED) {
        rate = atoi(argv[7]);
        int requests = atoi(argv[8]);
        assert(requests == 524288 || requests == 2097152);
        arrivals = requests/LANES;
        expires = arrivals/8;
        assert(depth == 1 && rate >= 32000 && rate <= 200000);
        assert(population/LANES >= expires+8);
    }
    assert(!clock_getcpuclockid(atoi(argv[5]), &cpu));
    assert(!pthread_barrier_init(&phase, NULL, LANES));
    pthread_t threads[LANES];
    int id[LANES];
    for (int j = 0; j < LANES; j++) {
        id[j] = j;
        assert(!pthread_create(&threads[j], NULL, run, &id[j]));
    }
    for (int j = 0; j < LANES; j++) assert(!pthread_join(threads[j], NULL));
    uint64_t lo = start[0], hi = finish[0], a = cpu_start[0], b = cpu_end[0];
    static unsigned char seen[LANES*OPS+1];
    for (int j = 0; j < LANES; j++) {
        if (start[j] < lo) lo = start[j];
        if (finish[j] > hi) hi = finish[j];
        if (cpu_start[j] < a) a = cpu_start[j];
        if (cpu_end[j] > b) b = cpu_end[j];
        if (flow == LIMITER)
            for (int i = 0; i < OPS; i++) {
                int seq = observed[j][i];
                assert(!seen[seq]);
                seen[seq] = 1;
                if (i) assert(observed[j][i-1] < seq);
            }
    }
    if (flow == PACED) {
        int n = LANES*arrivals;
        qsort(total, n, sizeof(*total), compare);
        qsort(service, n, sizeof(*service), compare);
        qsort(lag, n, sizeof(*lag), compare);
        printf("%d %llu %llu %llu %llu %llu %llu\n", n, (unsigned long long)(hi-lo),
               (unsigned long long)total[n/2], (unsigned long long)total[n*99/100],
               (unsigned long long)(b-a), (unsigned long long)service[n*99/100],
               (unsigned long long)lag[n*99/100]);
        return 0;
    }
    size_t n = LANES*OPS/depth;
    qsort(latency, n, sizeof(*latency), compare);
    printf("%d %llu %llu %llu %llu\n", LANES*OPS, (unsigned long long)(hi-lo),
           (unsigned long long)latency[n/2], (unsigned long long)latency[n*99/100],
           (unsigned long long)(b-a));
}
