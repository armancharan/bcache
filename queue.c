// Opt-in benchmark transport. One trusted owner, one server, one producer per slot.
#include "queue.h"
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <time.h>
#include <fcntl.h>
static Queue *q;
static int use_pipe;
static int pipe_fd=-1;
static unsigned clients,cap,cursor,used,ids[GROUP];

static uint64_t deadline,idle_since;
static uint32_t spin,policy,groups,commands;
// After a long gap, allow one short follow-up before returning to sleep.
enum { NORMAL, FIRST_AFTER_IDLE, WAIT_FOR_SECOND };
static int grace;
void bc_shm_flush(void){
    q->commands=commands;
    q->groups=groups;
}
static uint64_t parked_at;
static uint64_t ticks(void){return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);}
int32_t bc_shm_start(uint64_t id,uint64_t now) {
    if (!q) {
        const char *v=getenv("BC_TRIAL_FD");
        if (!v) return 0;
        int fd=atoi(v);
        struct stat st;
        if (fd<3 || fstat(fd,&st) || !S_ISREG(st.st_mode) ||
            st.st_uid!=getuid() || (st.st_mode&077) || st.st_size!=sizeof(Queue)) return 0;
        void *mem=mmap(NULL,sizeof(Queue),PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
        if(mem==MAP_FAILED)return 0;
        close(fd);
        q=mem;
    }
    unsigned status=atomic_load_explicit(&q->active,memory_order_acquire);
    if(!status || q->owner!=id)return 0;
    if(status==2){
        if(now>=deadline)return 0;
        if(parked_at){
            // A second request shortly after a wake signals a new burst.
            // Give it a short grace period even after a long idle interval.
            if(policy==ADAPTIVE){
                grace=ticks()-parked_at>=100000 ? FIRST_AFTER_IDLE : NORMAL;
                spin=grace ? 3000 : 25000;
            }
            parked_at=0;
        }
        return 1;
    }
    if(status!=1)return 0;
    clients=q->clients;cap=q->cap;
    if(!clients||clients>LIMIT||!cap||cap>GROUP)return 0;
    unsigned expected=1;
    if(!atomic_compare_exchange_strong(&q->active,&expected,2))return 0;
    // Older clients cannot send a wake signal.
    use_pipe=q->wake_version==NOTIFY_VERSION;
    if(use_pipe && pipe_fd<0){
        const char *p=getenv("BC_NOTIFY_FD");
        int fd=p?atoi(p):-1;
        struct stat info;
        int flags=fcntl(fd,F_GETFL);
        if(fd<3||flags<0||!(flags&O_NONBLOCK)||(flags&O_ACCMODE)!=O_RDONLY||
           fstat(fd,&info)||!S_ISFIFO(info.st_mode))return 0;
        pipe_fd=fd;
    }
    policy=(use_pipe||q->wake_version==WAKE_VERSION)?q->spin_ns:UINT32_MAX;
    spin=policy==ADAPTIVE ? 25000 : policy;
    parked_at=0;
    idle_since=0;
    deadline=now+500;
    groups=commands=0;
    grace=NORMAL;
    cursor=0;
    return 1;
}
// A request must be one complete plain GET or SET, never a pipeline.
static int valid(const unsigned char *p,unsigned n){
    if(n<19)return 0;
    int args=!memcmp(p,"*2\r\n$3\r\nGET\r\n",13)?1:!memcmp(p,"*3\r\n$3\r\nSET\r\n",13)?2:0;
    unsigned i=13;
    while(args-->0){
        if(i+6>n||p[i++]!='$')return 0;
        unsigned k=0,start=i;
        while(i<n&&p[i]>='0'&&p[i]<='9'){
            k=k*10+p[i++]-'0';
            if(k>PAYLOAD)return 0;
        }
        if(i==start||(i>start+1&&p[start]=='0')||i+4+k>n||memcmp(p+i,"\r\n",2))return 0;
        i+=2+k;
        if(memcmp(p+i,"\r\n",2))return 0;
        i+=2;
    }
    return i==n;
}
static void finish(unsigned id,const unsigned char *p,unsigned size){
    Mailbox *m=&q->slots[id];
    if(size>PAYLOAD){p=NULL;size=0;}
    if(size)memcpy(m->bytes,p,size);
    m->length=size;
    atomic_store_explicit(&m->state,2,memory_order_release);
}
uint64_t bc_shm_deadline(void){return deadline;}
int32_t bc_shm_pipe(void){return pipe_fd;}
int32_t bc_shm_take(unsigned char *dst,size_t space){
    if(atomic_load_explicit(&q->active,memory_order_acquire)!=2)return -1;
    // For a single producer, check a few times before reading two clocks
    // and crossing the FFI boundary again. Never wait to fill a group.
    if(clients==1 && spin){
        for(unsigned k=0;k<32;k++)
            if(atomic_load_explicit(&q->slots[0].state,memory_order_acquire)==1)break;
    }
    unsigned n=0;
    used=0;
    for(unsigned j=0;j<clients&&used<cap&&n+PAYLOAD<=space;j++){
        unsigned id=cursor;
        if(++cursor==clients)cursor=0;
        Mailbox *m=&q->slots[id];
        if(atomic_load_explicit(&m->state,memory_order_acquire)!=1)continue;
        unsigned w=m->length;
        if(w>PAYLOAD){finish(id,NULL,0);continue;}
        memcpy(dst+n,m->bytes,w);
        if(!valid(dst+n,w)){finish(id,NULL,0);continue;}
        ids[used++]=id;
        n+=w;
    }
    if(n && grace){
        if(grace==WAIT_FOR_SECOND || used>1){spin=25000;grace=NORMAL;}
        else grace=WAIT_FOR_SECOND;
    }
    if(n || spin==UINT32_MAX){idle_since=0;return n;}
    uint64_t now=ticks();
    if(!idle_since)idle_since=now;
    if(now-idle_since<spin)return 0;
    idle_since=0;
    // Pair with submit's state publication and parked check. A producer
    // either sees the park, or this second scan sees its request.
    parked_at=now;
    atomic_store_explicit(&q->parked,1,memory_order_seq_cst);
    if(use_pipe && !atomic_load(&q->active)){
        atomic_store(&q->parked,0);
        return -1;
    }
    for(unsigned j=0;j<clients;j++){
        if(atomic_load_explicit(&q->slots[j].state,memory_order_seq_cst)!=1)continue;
        // A producer that claimed the park owes a notification. Consume
        // that event before another park, even if the request is visible.
        if(!atomic_exchange(&q->parked,0))return use_pipe ? -2 : -1;
        parked_at=0;
        return 0;
    }
    if(use_pipe){q->waits++;return -2;}
    return -1; // release control PING and return to normal event loop
}
void bc_shm_reply(const unsigned char *p,size_t n){
    groups++;commands+=used;
    for(unsigned j=0;j<used;j++){
        size_t w=0;
        const unsigned char *cr=memchr(p,'\r',n);
        if(cr && (size_t)(cr-p)+2<=n){
            w=cr-p+2;
            if(*p=='$'&&p[1]!='-'){
                size_t len=0;
                for(const unsigned char *d=p+1;d<cr;d++)len=len*10+*d-'0';
                w+=len+2;
            }
        }
        if(w>n)w=0;
        finish(ids[j],p,w);
        p+=w;n-=w;
    }
}
