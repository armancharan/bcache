// Linux application-client sample. Each worker owns a disjoint key range,
// so every reply has an unambiguous expected value despite concurrency.
#ifdef NDEBUG
#error assertions required
#endif
#include <assert.h>
#include <errno.h>
#include <hiredis.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifndef LANES
#define LANES 32
#endif
_Static_assert(LANES == 4 || LANES == 32, "keep the dataset and command count fixed");
#ifndef WINDOWS
#define WINDOWS 1
#endif
_Static_assert(WINDOWS >= 1 && WINDOWS <= 64, "bound client memory");
#ifndef POPULATION
#define POPULATION 65536
#endif
#ifndef PERIOD_COMMANDS
#define PERIOD_COMMANDS 131072
#endif
// Every key belongs to one lane. Setup and verification use full batches.
_Static_assert(POPULATION >= 512 && POPULATION <= 2097152 && POPULATION%(16*LANES)==0,
               "invalid lane size");
_Static_assert(PERIOD_COMMANDS >= 512 && PERIOD_COMMANDS <= 524288 && PERIOD_COMMANDS%(16*LANES)==0,
               "invalid command count");
enum { CLIENTS=LANES, KEYS=POPULATION/CLIENTS, PERIOD_OPS=PERIOD_COMMANDS/CLIENTS,
       OPS=PERIOD_OPS*WINDOWS, MAX_PIPE=16 };
static clockid_t server_clock;
static int measure_cpu;
static uint64_t first_cpu[CLIENTS], last_cpu[CLIENTS];

static uint64_t server_ns(void) {
    struct timespec t;
    assert(clock_gettime(server_clock, &t) == 0);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static pthread_barrier_t ready;
static int port, depth;
static unsigned seed;
// Optional depth-one arrival schedule. Each lane stays synchronous. If a
// reply is late the next request retains its original due time.
static unsigned rate;
static int jitter;
static uint64_t epoch, *delays, *totals;
static uint64_t begin[CLIENTS], end[CLIENTS], latency[CLIENTS*OPS];

static uint64_t ns(void) {
    struct timespec t;
    assert(clock_gettime(CLOCK_MONOTONIC, &t) == 0);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static void wait_for(uint64_t due) {
    if (ns() >= due) return;
    struct timespec t = {due/1000000000, due%1000000000};
    int rc;
    do {
        rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, NULL);
    } while (rc == EINTR);
    assert(rc == 0);
}

static uint32_t draw(uint32_t *state) {
    uint32_t x = *state;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    return *state = x;
}

typedef struct { int op, id; unsigned version; } Request;
enum { HIT, MISS, WRITE };

static size_t payload(Request r, char *dst) {
    size_t size = (size_t[]){64, 128, 256, 1024}[(r.id+r.version)%4];
    memset(dst, r.id ^ r.version, size);
    memcpy(dst, &r.id, sizeof r.id);
    memcpy(dst+sizeof r.id, &r.version, sizeof r.version);
    return size;
}

static void append(redisContext *c, Request r) {
    char k[32], data[1024];
    int len = snprintf(k, sizeof k, "%s:%011d", r.op == MISS ? "miss" : "user", r.id);
    assert(len == 16);
    if (r.op == WRITE) {
        size_t n = payload(r, data);
        assert(redisAppendCommand(c, "SET %s %b EX 3600", k, data, n) == REDIS_OK);
    } else {
        assert(redisAppendCommand(c, "GET %s", k) == REDIS_OK);
    }
}

static void verify(redisContext *c, Request r) {
    void *raw = NULL;
    assert(redisGetReply(c, &raw) == REDIS_OK && raw);
    redisReply *v = raw;
    if (r.op == WRITE) {
        assert(v->type == REDIS_REPLY_STATUS && v->len == 2 && !memcmp(v->str, "OK", 2));
    } else if (r.op == MISS) {
        assert(v->type == REDIS_REPLY_NIL);
    } else {
        char data[1024];
        size_t n = payload(r, data);
        assert(v->type == REDIS_REPLY_STRING && v->len == n && !memcmp(v->str, data, n));
    }
    freeReplyObject(v);
}

static void *worker(void *arg) {
    int lane = *(int *)arg;
    struct timeval timeout = {5, 0};
    redisContext *c = redisConnectWithTimeout("127.0.0.1", port, timeout);
    assert(c && !c->err && redisSetTimeout(c, timeout) == REDIS_OK);
    uint32_t rng = 1 + seed * CLIENTS + lane;
    // Keep arrival randomness independent of the command stream.
    uint32_t arrivals = (0x93ca517bu ^ rng)*0x9e3779b1u;
    unsigned version[KEYS] = {0};
    Request pending[MAX_PIPE];
    for (int phase = 0; phase < 3; phase++) {
        int n = phase == 1 ? OPS : KEYS;
        int width = phase == 1 ? depth : MAX_PIPE;
        pthread_barrier_wait(&ready);
        if (phase == 1 && rate) {
            if (!lane) epoch = ns()+20000000;
            pthread_barrier_wait(&ready);
            wait_for(epoch);
        }
        if (phase == 1 && measure_cpu) first_cpu[lane] = server_ns();
        if (phase == 1) begin[lane] = ns();
        for (int i = 0; i < n; i += width) {
            uint64_t due = 0;
            if (phase == 1 && rate) {
                // Jitter gives each lane an independent uniform offset in
                // every period, with no reordering and exactly OPS requests.
                if (jitter) {
                    uint64_t period = (uint64_t)CLIENTS*1000000000/rate;
                    uint64_t offset = ((uint64_t)draw(&arrivals)*period)>>32;
                    due = epoch + (uint64_t)(i*CLIENTS)*1000000000/rate + offset;
                } else {
                    due = epoch + (uint64_t)(i*CLIENTS+lane)*1000000000/rate;
                }
                wait_for(due);
            }
            uint64_t start = ns();
            for (int j = 0; j < width; j++) {
                int k = i+j, op = phase ? HIT : WRITE;
                if (phase == 1) {
                    unsigned p = draw(&rng)%10;
                    op = p < 8 ? HIT : p == 8 ? MISS : WRITE;
                    // 80% of requests target the hottest eighth of the lane.
                    int hot = draw(&rng)%5 != 0;
                    int cutoff = KEYS/8;
                    k = hot ? (int)(draw(&rng)%cutoff) : cutoff + (int)(draw(&rng)%(KEYS-cutoff));
                    if (op == WRITE) version[k]++;
                }
                pending[j] = (Request){op, lane*KEYS+k, version[k]};
                append(c, pending[j]);
            }
            for (int j = 0; j < width; j++) verify(c, pending[j]);
            if (phase == 1) {
                uint64_t done = ns();
                size_t slot = (lane*OPS+i)/width;
                latency[slot] = done-start;
                if (rate) {
                    assert(start >= due);
                    delays[slot] = start-due;
                    totals[slot] = done-due;
                }
            }
        }
        if (phase == 1) end[lane] = ns();
        if (phase == 1 && measure_cpu) last_cpu[lane] = server_ns();
    }
    redisFree(c);
    return NULL;
}

static int compare(const void *l, const void *r) {
    uint64_t x = *(const uint64_t *)l, y = *(const uint64_t *)r;
    return (x > y) - (x < y);
}

#if WINDOWS > 1
// Group by scheduled slot, including late completions in their original
// window. Analyze only after all workers exit. The global sort below
// still covers the entire run.
static uint64_t window_p99(const uint64_t *samples, int window) {
    static uint64_t scratch[CLIENTS*PERIOD_OPS];
    for (int lane = 0; lane < CLIENTS; lane++)
        memcpy(scratch+lane*PERIOD_OPS, samples+lane*OPS+window*PERIOD_OPS,
               PERIOD_OPS*sizeof(*samples));
    qsort(scratch, CLIENTS*PERIOD_OPS, sizeof(*samples), compare);
    return scratch[CLIENTS*PERIOD_OPS*99/100];
}
#endif

int main(int argc, char **argv) {
    assert(argc >= 4 && argc <= 6);
    if (argc >= 5) {
        int pid = atoi(argv[4]);
        assert(pid > 0 && clock_getcpuclockid(pid, &server_clock) == 0);
        measure_cpu = 1;
    }
    port = atoi(argv[1]);
    depth = atoi(argv[2]);
    seed = atoi(argv[3]);
    assert(depth == 1 || depth == MAX_PIPE);
    if (argc == 6) {
        rate = atoi(argv[5]);
        jitter = getenv("JITTER") && !strcmp(getenv("JITTER"), "1");
        assert(depth == 1 && rate >= 1000 && rate <= 1000000);
        delays = calloc(CLIENTS*OPS, sizeof *delays);
        totals = calloc(CLIENTS*OPS, sizeof *totals);
        assert(delays && totals);
    }
    pthread_t threads[CLIENTS];
    int ids[CLIENTS];
    assert(!pthread_barrier_init(&ready, NULL, CLIENTS));
    for (int j = 0; j < CLIENTS; j++) {
        ids[j] = j;
        assert(!pthread_create(&threads[j], NULL, worker, &ids[j]));
    }
    for (int j = 0; j < CLIENTS; j++) assert(!pthread_join(threads[j], NULL));
    uint64_t a = begin[0], b = end[0];
    for (int j = 1; j < CLIENTS; j++) {
        if (begin[j] < a) a = begin[j];
        if (end[j] > b) b = end[j];
    }
#if WINDOWS > 1
    assert(rate && depth == 1);
    for (int w = 0; w < WINDOWS; w++)
        printf("window %d %llu %llu %llu\n", w,
               (unsigned long long)window_p99(delays, w),
               (unsigned long long)window_p99(latency, w),
               (unsigned long long)window_p99(totals, w));
#endif
    if (rate) a = epoch;
    size_t count = CLIENTS*OPS/depth;
    qsort(latency, count, sizeof(*latency), compare);
    printf("%d %llu %llu %llu", CLIENTS*OPS, (unsigned long long)(b-a),
           (unsigned long long)latency[count/2], (unsigned long long)latency[count*99/100]);
    if (measure_cpu) {
        uint64_t lo = first_cpu[0], hi = last_cpu[0];
        for (int j = 1; j < CLIENTS; j++) {
            if (first_cpu[j] < lo) lo = first_cpu[j];
            if (last_cpu[j] > hi) hi = last_cpu[j];
        }
        assert(hi > lo);
        printf(" %llu", (unsigned long long)(hi-lo));
    }
    if (rate) {
        qsort(delays, count, sizeof(*delays), compare);
        qsort(totals, count, sizeof(*totals), compare);
        printf(" %llu %llu %llu %llu", (unsigned long long)delays[count*99/100],
               (unsigned long long)totals[count/2], (unsigned long long)totals[count*99/100],
               (unsigned long long)totals[count*999/1000]);
        free(delays);
        free(totals);
    }
    putchar('\n');
    return 0;
}
