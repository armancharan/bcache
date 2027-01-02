// Fixed-size binary data, one Linux loopback connection. Keep assertions on.
#ifdef NDEBUG
#error assertions required
#endif
#include <assert.h>
#include <hiredis.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/time.h>

enum { COUNTER, SMALL, SESSION, LARGE, HASH, SET, ZSET, LIST, LOCAL_ID, WIDE_ID, SPARSE_ID };
enum { WIDTH = 64, OPS = 262144 };
static int kind, keys, fields, length;
static uint64_t samples[OPS/WIDTH];

static uint64_t stamp(clockid_t id) {
    struct timespec ts;
    assert(clock_gettime(id,&ts)==0);
    return ts.tv_sec*1000000000ULL+ts.tv_nsec;
}
static int cmp(const void *a,const void *b) {
    uint64_t x=*(const uint64_t *)a,y=*(const uint64_t *)b;
    return (x>y)-(x<y);
}

static void payload(char *dst, int index, int rev) {
    uint32_t x=index*2654435761u+rev;
    for(int i=0;i<length;i+=4) {
        x^=x<<13; x^=x>>17; x^=x<<5;
        memcpy(dst+i,&x,4);
    }
}

static int is_set(void) { return kind==SET || kind>=LOCAL_ID; }

static void issue(redisContext *c,int index,int rev,int fill,int write) {
    int k=index/fields, f=index%fields, rc;
    char value[1024];
    if (write && kind!=COUNTER && kind!=ZSET && !is_set()) payload(value,index,rev);
    if (kind==COUNTER)
        rc=redisAppendCommand(c,fill?"SET obj:%08d 0":write?"INCR obj:%08d":"GET obj:%08d",k);
    else if (kind<=LARGE)
        rc=redisAppendCommand(c,!write?"GET obj:%08d":kind==SESSION?
            "SET obj:%08d %b EX 3600":"SET obj:%08d %b",k,value,(size_t)length);
    else if (kind==HASH)
        rc=redisAppendCommand(c,write?"HSET obj:%08d f:%06d %b":"HGET obj:%08d f:%06d",
                              k,f,value,(size_t)length);
    else if (kind>=LOCAL_ID) {
        // Permute insert order. All tested cardinalities are powers of two.
        long long id=(f*73)%fields;
        if (kind==WIDE_ID) id+=5000000000LL+(long long)k*4096;
        if (kind==SPARSE_ID) id=id*1000000007LL+k;
        rc=redisAppendCommand(c,!write?"SISMEMBER obj:%08d %lld":
                              rev%2?"SREM obj:%08d %lld":"SADD obj:%08d %lld",k,id);
    }
    else if (kind==SET)
        rc=redisAppendCommand(c,!write?"SISMEMBER obj:%08d m:%06d":
                              rev%2?"SREM obj:%08d m:%06d":"SADD obj:%08d m:%06d",k,f);
    else if (kind==ZSET)
        rc=write?redisAppendCommand(c,"ZADD obj:%08d %d m:%06d",k,f+rev*fields,f):
                 redisAppendCommand(c,"ZSCORE obj:%08d m:%06d",k,f);
    else
        rc=fill?redisAppendCommand(c,"RPUSH obj:%08d %b",k,value,(size_t)length):
           redisAppendCommand(c,write?"LSET obj:%08d %d %b":"LINDEX obj:%08d %d",k,f,value,(size_t)length);
    assert(rc==REDIS_OK);
}

static void check(redisContext *c,int index,int rev,int fill,int write) {
    void *raw=NULL;
    assert(redisGetReply(c,&raw)==REDIS_OK && raw);
    redisReply *r=raw;
    if (r->type==REDIS_REPLY_ERROR) fprintf(stderr,"%s\n",r->str);
    if (is_set() || (write && (kind==HASH || kind==ZSET)))
        assert(r->type==REDIS_REPLY_INTEGER && r->integer==(is_set()?(write || !(rev%2)):fill));
    else if (fill && kind==LIST)
        assert(r->type==REDIS_REPLY_INTEGER && r->integer==index%fields+1);
    else if (kind==COUNTER && write && !fill)
        assert(r->type==REDIS_REPLY_INTEGER && r->integer==rev);
    else if (write)
        assert(r->type==REDIS_REPLY_STATUS && !strcmp(r->str,"OK"));
    else {
        char value[1024];
        int n=length;
        if(kind==COUNTER || kind==ZSET)
            n=snprintf(value,sizeof value,"%d",kind==COUNTER?rev:index%fields+rev*fields);
        else payload(value,index,rev);
        assert(r->type==REDIS_REPLY_STRING && r->len==(size_t)n && !memcmp(value,r->str,n));
    }
    freeReplyObject(r);
}

int main(int argc,char **argv) {
    assert(argc==7);
    struct timeval timeout={5,0};
    redisContext *c=redisConnectWithTimeout("127.0.0.1",atoi(argv[1]),timeout);
    assert(c && !c->err && redisSetTimeout(c,timeout)==REDIS_OK);
    clockid_t cpu;
    assert(!clock_getcpuclockid(atoi(argv[2]),&cpu));
    kind=atoi(argv[3]); keys=atoi(argv[4]); fields=atoi(argv[5]);
    uint32_t seed=atoi(argv[6]);
    assert(seed && kind>=0 && kind<=SPARSE_ID && keys>0 && keys<=1000000);
    assert((fields==1 && kind<HASH) || (kind>=HASH && (fields>=8 && fields<=8192)));
    if (kind>=LOCAL_ID) assert((fields&(fields-1))==0);
    assert(keys<=2000000/fields);
    int count=keys*fields;
    assert(count%WIDTH==0 && count<=2000000);
    length=kind==SESSION?128:kind==LARGE?1024:16;
    int *versions=calloc(count,sizeof *versions);
    assert(versions);
    uint64_t load_ns=0, load_cpu=0;
    for (int phase=0;phase<3;phase++) {
        int n=phase==1?OPS:count;
        uint64_t t=stamp(CLOCK_MONOTONIC), u=stamp(cpu);
        for(int i=0;i<n;i+=WIDTH) {
            int idx[WIDTH],rev[WIDTH],write[WIDTH];
            uint64_t start=stamp(CLOCK_MONOTONIC);
            for(int j=0;j<WIDTH;j++) {
                idx[j]=i+j;
                write[j]=phase==0;
                if(phase==1) {
                    seed^=seed<<13; seed^=seed>>17; seed^=seed<<5;
                    idx[j]=seed%count;
                    write[j]=(i+j)%5==0;
                    if(is_set() && write[j] && idx[j]%fields==0) idx[j]++;
                    versions[idx[j]]+=write[j];
                }
                rev[j]=versions[idx[j]];
                issue(c,idx[j],rev[j],phase==0,write[j]);
            }
            for(int j=0;j<WIDTH;j++) check(c,idx[j],rev[j],phase==0,write[j]);
            if(phase==1) samples[i/WIDTH]=stamp(CLOCK_MONOTONIC)-start;
        }
        if(phase==0) {
            load_ns=stamp(CLOCK_MONOTONIC)-t;
            load_cpu=stamp(cpu)-u;
        }
        if(phase==1) {
            uint64_t elapsed=stamp(CLOCK_MONOTONIC)-t, used=stamp(cpu)-u;
            qsort(samples,OPS/WIDTH,sizeof(*samples),cmp);
            printf("%d %llu %llu %llu\n",OPS,(unsigned long long)elapsed,
                   (unsigned long long)used,(unsigned long long)samples[OPS/WIDTH*99/100]);
        }
        if(phase<2) { puts("sample"); fflush(stdout); assert(getchar()=='\n'); }
    }
    // Full membership readback above plus cardinality rules out phantom members.
    if (is_set()) {
        for (int i=0;i<keys;i+=WIDTH) {
            int end=keys-i<WIDTH?keys:i+WIDTH;
            for (int j=i;j<end;j++)
                assert(redisAppendCommand(c,"SCARD obj:%08d",j)==REDIS_OK);
            for (int j=i;j<end;j++) {
                int n=0;
                for (int f=0;f<fields;f++) n+=!(versions[j*fields+f]%2);
                void *raw=NULL;
                assert(redisGetReply(c,&raw)==REDIS_OK && raw);
                redisReply *r=raw;
                assert(r->type==REDIS_REPLY_INTEGER && r->integer==n);
                freeReplyObject(r);
            }
        }
    }
    if (getenv("KEY_SWEEP") && !strcmp(getenv("KEY_SWEEP"),"1")) {
        // Delete each key exactly once after readback, in a seeded shuffle.
        assert(keys%WIDTH==0);
        for(int i=0;i<keys;i++) versions[i]=i;
        for(int i=keys-1;i>0;i--) {
            seed^=seed<<13; seed^=seed>>17; seed^=seed<<5;
            int j=seed%(i+1), tmp=versions[i];
            versions[i]=versions[j];
            versions[j]=tmp;
        }
        uint64_t t=stamp(CLOCK_MONOTONIC), u=stamp(cpu);
        for(int i=0;i<keys;i+=WIDTH) {
            for(int j=0;j<WIDTH;j++)
                assert(redisAppendCommand(c,"DEL obj:%08d",versions[i+j])==REDIS_OK);
            for(int j=0;j<WIDTH;j++) {
                void *raw=NULL;
                assert(redisGetReply(c,&raw)==REDIS_OK && raw);
                redisReply *r=raw;
                assert(r->type==REDIS_REPLY_INTEGER && r->integer==1);
                freeReplyObject(r);
            }
        }
        printf("%llu %llu %llu %llu\n",(unsigned long long)load_ns,
               (unsigned long long)load_cpu,(unsigned long long)(stamp(CLOCK_MONOTONIC)-t),
               (unsigned long long)(stamp(cpu)-u));
    }
    free(versions);
    redisFree(c);
}
