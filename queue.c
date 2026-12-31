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
static Line *lines;
static Writable *journal;
static DoubleLog *banks;
static unsigned threshold;
static int grant;
static uint64_t generation;
static int mirror;
#ifdef HAS_CELLS
// Mapping-lifetime, immutable name -> slot index. Only the server resolves
// byte strings. Handles never contain a keyspace row or an arena address.
static Registry *registry;
static BytePool *pool;
static WritePool *writer;
static unsigned count;
static unsigned short directory[2*KEYS];
static int opened;

static int index_names(void){
    count=registry->count;
    if(!count || count>KEYS)return 0;
    memset(directory,0,sizeof directory);
    for(unsigned i=0;i<count;i++){
        Name *key=&registry->names[i];
        if(key->len>KEY_BYTES)return 0;
        unsigned j=bucket(key->bytes,key->len)%(2*KEYS);
        while(directory[j]){
            Name *other=&registry->names[directory[j]-1];
            if(other->len==key->len && !memcmp(other->bytes,key->bytes,key->len))return 0;
            j=(j+1)%(2*KEYS);
        }
        directory[j]=i+1;
    }
    return 1;
}

// Server-private, sorted by word offset. Scan adjacent spans in memory
// order. Stable handles index the reverse map, never this moving array.
typedef struct { uint16_t start,end,id; } Span;
static Span spans[KEYS];
static uint16_t at[KEYS]; // one based
static uint64_t serial;
static unsigned used_words,total;

static void reset_cells(void){
    for(unsigned i=0;i<count;i++)atomic_store(&registry->cells[i],0);
    if(pool){
        memset(at,0,sizeof at);
        used_words=total=0;
    }
}

static void release_span(unsigned id){
    if(!at[id])return;
    unsigned i=at[id]-1;
    at[id]=0;
    used_words-=spans[i].end-spans[i].start;
    total--;
    memmove(spans+i,spans+i+1,(total-i)*sizeof(Span));
    for(;i<total;i++)at[spans[i].id]=i+1;
}

static unsigned span_start(unsigned i){return i==total ? POOL_WORDS : spans[i].start;}

// Moves only go left, so no reference can recur during one publication.
// Retire before overwriting any shared word, including overlapping moves.
static void slide_left(unsigned i,unsigned pos){
    Span *s=&spans[i];
    if(s->start==pos)return;
    Cell old=atomic_exchange(&registry->cells[s->id],0);
    atomic_thread_fence(memory_order_release);
    for(unsigned j=s->start;j<s->end;j++){
        Cell word=atomic_load_explicit(&pool->words[j],memory_order_relaxed);
        atomic_store_explicit(&pool->words[pos+j-s->start],word,memory_order_relaxed);
    }
    s->end-=s->start-pos;
    s->start=pos;
    Cell mask=(Cell)FIELD_MASK<<(64+FIELD_BITS);
    atomic_store(&registry->cells[s->id],(old&~mask)|((Cell)pos<<(64+FIELD_BITS)));
}

static int reserve_span(unsigned id,unsigned words){
    if(at[id]){
        Span *s=&spans[at[id]-1];
        if(s->start+words<=span_start(at[id])){
            used_words=used_words-(s->end-s->start)+words;
            s->end=s->start+words;
            return s->start;
        }
        release_span(id);
    }
    if(used_words+words>POOL_WORDS)return -1;
    // Take the first gap large enough. Only a fragmented pool needs
    // the second pass to minimize the number of live words moved.
    unsigned pos=0,next=0;
    // A packed prefix has no gaps. Rebuilding it after a full batch
    // should visit each span once, not rescan all predecessors per SET.
    if(total && spans[total-1].end==used_words){
        pos=used_words;
        next=total;
    }
    while(next<total && pos+words>spans[next].start)pos=spans[next++].end;
    if(pos+words>POOL_WORDS){
        unsigned best=POOL_WORDS,left=0,live=0,begin=0;
        for(unsigned right=0;right<=total;right++){
            while(span_start(right)>=begin+live+words){
                if(live<best){
                    best=live;
                    next=left;
                    pos=begin;
                }
                live-=spans[left].end-spans[left].start;
                begin=spans[left++].end;
            }
            if(right<total)live+=spans[right].end-spans[right].start;
        }
        while(pos+words>span_start(next)){
            slide_left(next,pos);
            pos=spans[next++].end;
        }
    }
    memmove(spans+next+1,spans+next,(total-next)*sizeof(Span));
    spans[next]=(Span){pos,pos+words,id};
    total++;
    for(unsigned i=next;i<total;i++)at[spans[i].id]=i+1;
    used_words+=words;
    return pos;
}

static Cell external(unsigned index,unsigned len){
    uint64_t ref=(++serial<<(2*FIELD_BITS))|((uint64_t)index<<FIELD_BITS)|len;
    return ((Cell)ref<<64)|EXTERNAL;
}

static Cell pack_bulk(unsigned id,const unsigned char *bulk,size_t n){
    if(n<6 || n>MAX_BYTES+9 || bulk[0]!='$')return 0;
    unsigned i=1,len=0;
    while(i<n && bulk[i]>='0' && bulk[i]<='9'){
        len=len*10+bulk[i++]-'0';
        if(len>MAX_BYTES)return 0;
    }
    if(i==1 || i+len+4!=n || memcmp(bulk+i,"\r\n",2) ||
       memcmp(bulk+n-2,"\r\n",2))return 0;
    const unsigned char *p=bulk+i+2;
    if(len==8){
        uint64_t value;
        memcpy(&value,p,8);
        return ((Cell)value<<64)|PRESENT;
    }
    if(!pool || serial==(UINT64_MAX>>(2*FIELD_BITS)))return 0;
    if(!len)return external(0,0);
    unsigned words=(len+15)/16;
    int index=reserve_span(id,words);
    if(index<0)return 0;
    // A reader observing a replacement word must see the preceding
    // retirement when it rechecks the reference after its acquire fence.
    atomic_thread_fence(memory_order_release);
    // Only the tail can be short. Full words need no variable-size copy.
    for(unsigned j=0;j<len/16;j++){
        Cell value;
        memcpy(&value,p+16*j,16);
        atomic_store_explicit(&pool->words[index+j],value,memory_order_relaxed);
    }
    if(len%16){
        Cell value=0;
        memcpy(&value,p+(len&~15u),len%16);
        atomic_store_explicit(&pool->words[index+words-1],value,memory_order_relaxed);
    }
    return external(index,len);
}

static unsigned find_cell(const unsigned char *key,size_t k){
    if(k>KEY_BYTES)return KEYS;
    unsigned j=bucket(key,k)%(2*KEYS);
    while(directory[j]){
        unsigned id=directory[j]-1;
        Name *name=&registry->names[id];
        if(name->len==k && !memcmp(name->bytes,key,k))return id;
        j=(j+1)%(2*KEYS);
    }
    return KEYS;
}

// Invoked while grants are closed. An unsupported value retires its image.
static void update_cell(const unsigned char *key,size_t k,const unsigned char *bulk,size_t n,int fill){
    unsigned id=find_cell(key,k);
    if(id==KEYS)return;
    if(pool){
        if(fill && (atomic_load(&registry->cells[id])&(PRESENT|EXTERNAL)))return;
        atomic_store(&registry->cells[id],0);
    }
    Cell image=pack_bulk(id,bulk,n);
    if(pool && (!(image&EXTERNAL) || !((image>>64)&FIELD_MASK)))release_span(id);
    atomic_store(&registry->cells[id],image);
}

static void open_cells(void){
    generation+=16;
    for(unsigned i=0;i<count;i++){
        Cell prior=atomic_load(&registry->cells[i]);
        atomic_store(&registry->cells[i],prior|generation|OWNED);
    }
    opened=1;
}

// A revoked cell holds the last committed image. No producer can reuse
// its staging bytes until the server grants ownership again. Serialize in
// registration order, in whole frames that fit the existing drain buffer.
static uint16_t changed[KEYS];
static unsigned fold,dirty;

static unsigned char *decimal(unsigned char *p,unsigned n){
    if(n>=1000)*p++='0'+n/1000;
    if(n>=100)*p++='0'+n/100%10;
    if(n>=10)*p++='0'+n/10%10;
    *p++='0'+n%10;
    return p;
}

static int drain_cells(unsigned char *dst,size_t space,unsigned stop){
    unsigned used=0;
    while(fold<stop){
        unsigned id=changed[fold];
        Cell cell=atomic_load(&registry->cells[id]);
        uint64_t ref=cell>>64;
        unsigned len=(cell&EXTERNAL)?ref&FIELD_MASK:8;
        Name *name=&registry->names[id];
        unsigned k=name->len;
        if(k>KEY_BYTES || len>MAX_BYTES)return -1;
        if(space-used<32+k+len)return used?(int)used:-1;
        unsigned char *p=dst+used;
        memcpy(p,"*3\r\n$3\r\nSET\r\n$",14);
        p=decimal(p+14,k);
        memcpy(p,"\r\n",2);p+=2;
        memcpy(p,name->bytes,k);p+=k;
        memcpy(p,"\r\n$",3);p+=3;
        unsigned char *bulk=p-1;
        p=decimal(p,len);
        memcpy(p,"\r\n",2);p+=2;
        if(cell&EXTERNAL){
            unsigned block=(ref>>FIELD_BITS)&FIELD_MASK;
            if(!writer || block>=STAGE_BLOCKS || block*64+len>sizeof writer->stage)return -1;
            const _Atomic Cell *src=writer->stage+block*4;
            for(unsigned j=0;j<len/16;j++){
                Cell word=atomic_load_explicit(src+j,memory_order_relaxed);
                memcpy(p+j*16,&word,16);
            }
            if(len%16){
                Cell word=atomic_load_explicit(src+len/16,memory_order_relaxed);
                memcpy(p+(len&~15u),&word,len%16);
            }
        }else memcpy(p,&ref,8);
        p+=len;
        memcpy(p,"\r\n",2);p+=2;
        if(cell&EXTERNAL)atomic_store(&registry->cells[id],pack_bulk(id,bulk,p-bulk));
        used=p-dst;
        fold++;
    }
    return used;
}

// Revoke every grant before moving any records. Only a completed CAS
// can make a producer's bytes visible to the server.
static void close_cells(void){
    if(!opened)return;
    opened=0;
    dirty=fold=0;
    unsigned first=total;
    for(unsigned i=0;i<count;i++){
        Cell prior=atomic_exchange(&registry->cells[i],0);
        if(!(prior&(PRESENT|EXTERNAL)))continue;
        Cell flags=(prior&EXTERNAL)?(prior&(EXTERNAL|CHANGED)):PRESENT;
        atomic_store(&registry->cells[i],((prior>>64)<<64)|flags);
        if(!(prior&CHANGED))continue;
        changed[dirty++]=i;
        if(pool && at[i]){
            unsigned index=at[i]-1;
            if(index<first)first=index;
            used_words-=spans[index].end-spans[index].start;
            at[i]=0;
        }
    }
    // Compact the private index once even if every key was overwritten.
    unsigned keep=first;
    for(unsigned i=first;i<total;i++){
        if(!at[spans[i].id])continue;
        spans[keep]=spans[i];
        at[spans[i].id]=++keep;
    }
    total=keep;
}
#endif

// Pending bytes remain pinned until a full drain precedes the next grant.
int32_t bc_shm_pending(void){
#ifdef HAS_CELLS
    return writer && mirror && (opened || fold<dirty);
#else
    return 0;
#endif
}

int32_t bc_shm_focus(unsigned char *dst,size_t space,const unsigned char *key,size_t k){
#ifdef HAS_CELLS
    close_cells();
    if(fold==dirty)return 0;
    // Resolve the name once. Only registered keys can have a dependency,
    // and the unconsumed suffix is still in increasing handle order.
    unsigned id=find_cell(key,k);
    if(id!=KEYS){
        unsigned lo=fold,hi=dirty;
        while(lo<hi){
            unsigned mid=(lo+hi)/2;
            if(changed[mid]<id)lo=mid+1;
            else hi=mid;
        }
        if(lo<dirty && changed[lo]==id){
            memmove(changed+fold+1,changed+fold,(lo-fold)*sizeof(*changed));
            changed[fold]=id;
        }
    }
    // Even an unrelated request retires one record. A required write
    // consumes that same budget. Never wait for an empty socket round.
    return drain_cells(dst,space,fold+1);
#endif
    return 0;
}
// A new session starts a new epoch. No socket reclassification is
// needed until a direct-enabled session can actually publish entries.
int32_t bc_shm_visible(void){
#ifdef HAS_CELLS
    if(pool && mirror)return 2; // populate on ordinary TCP GET too
#endif
    return mirror;
}
void bc_shm_revoke(void){
#ifdef HAS_CELLS
    if(registry)reset_cells();
#endif
    if(lines)atomic_fetch_add(&q->epoch,1);
    mirror=0;
}
static int use_pipe;
static int pipe_fd=-1;
static unsigned clients,cap,cursor,used,ids[GROUP],widths[GROUP];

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
#ifdef __linux__
static uint64_t monotonic_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}
static uint64_t ticks(void){return monotonic_ns();}
#else
static uint64_t monotonic_ns(void){return clock_gettime_nsec_np(CLOCK_MONOTONIC);}
static uint64_t ticks(void){return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);}
#endif
int32_t bc_shm_start(uint64_t id,uint64_t now,uint64_t eligible) {
    if (!q) {
        const char *v=getenv("BC_TRIAL_FD");
        if (!v) return 0;
        int fd=atoi(v);
        struct stat st;
        if (fd<3 || fstat(fd,&st) || !S_ISREG(st.st_mode) ||
            st.st_uid!=getuid() || (st.st_mode&077) || (st.st_size!=sizeof(Queue)&&st.st_size!=sizeof(Shared)&&st.st_size!=sizeof(Writable)&&st.st_size!=sizeof(DoubleLog)
#ifdef HAS_CELLS
            &&st.st_size!=sizeof(Registry)&&st.st_size!=sizeof(BytePool)&&st.st_size!=sizeof(WritePool)
#endif
            )) return 0;
        void *mem=mmap(NULL,st.st_size,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
        if(mem==MAP_FAILED)return 0;
        close(fd);
        q=mem;
#ifdef HAS_CELLS
        if(st.st_size==sizeof(Registry))registry=mem;
        if(st.st_size==sizeof(WritePool))writer=mem;
        if(st.st_size==sizeof(BytePool)||writer){pool=mem;registry=&pool->base;}
#endif
        if(st.st_size==sizeof(DoubleLog))banks=mem;
        if(st.st_size==sizeof(Writable)||banks)journal=mem;
        if(st.st_size==sizeof(Shared)||journal)lines=((Shared*)mem)->lines;
    }
    unsigned status=atomic_load_explicit(&q->active,memory_order_acquire);
    if(!status || q->owner!=id)return 0;
    mirror=lines && eligible && q->direct;
    grant=journal && mirror && eligible>=2 && q->direct==2 && q->clients==1 && q->wake_version==NOTIFY_VERSION;
#ifdef HAS_CELLS
    if(registry){
        if(status==1){
            if(!index_names()){count=0;return 0;}
            reset_cells();
        }
        mirror=eligible>=(writer?3:2) && q->direct==3 && q->clients==1 && q->wake_version==NOTIFY_VERSION;
        if(!mirror)reset_cells();
        grant=mirror;
    }
#endif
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
    deadline=now+500;
    if(banks)threshold=banks->threshold>0 && banks->threshold<=LOG_CAP ? banks->threshold : LOG_CAP;
    if(lines || mirror){
        atomic_fetch_add(&q->epoch,1);
        atomic_store(&q->until_ms,deadline);
    }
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
    groups=commands=0;
    grace=NORMAL;
    cursor=0;
    return 1;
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
        widths[used]=w;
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
    if(use_pipe){
        q->waits++;
#ifdef HAS_CELLS
        if(registry && grant)open_cells();
        else
#endif
        if(grant){
            if(banks){
                generation+=UINT64_C(1)<<32;
                atomic_store(&banks->head,generation);
            }else generation+=256;
            atomic_store(&journal->token,generation);
        }
        return -2;
    }
    return -1; // release control PING and return to normal event loop
}
// Only the server searches for a write target. A socket invalidation must
// never evict a different key, even when both ways of the set are occupied.
enum Admission { MATCH_ONLY, USE_VACANCY, ALLOW_REPLACEMENT };
static Line *locate(const unsigned char *key,unsigned k,uint64_t epoch,enum Admission mode){
    // Two lines per set. Always replace an exact match before reusing
    // an empty slot, so an older copy cannot reappear after eviction.
    Line *first=&lines[bucket(key,k)&~1u], *line=first;
    for(int j=0;j<2;j++){
        Line *candidate=first+j;
        if(atomic_load(&candidate->words[0])!=epoch){
            line=candidate;
            if(j==0 && atomic_load(&first[1].words[0])!=epoch)break;
            continue;
        }
        uint64_t old[7];
        for(int i=0;i<7;i++)old[i]=atomic_load(&candidate->words[i]);
        Image prior;
        memcpy(&prior,old,sizeof prior);
        if(prior.key_len==k&&!memcmp(prior.data,key,k)){return candidate;}
    }
    // TCP fills may use a vacant way but must preserve unrelated hits.
    if(mode==ALLOW_REPLACEMENT || (mode==USE_VACANCY && atomic_load(&line->words[0])!=epoch))return line;
    return NULL;
}
void bc_shm_invalidate(const unsigned char *key,size_t k){
#ifdef HAS_CELLS
    if(registry){update_cell(key,k,NULL,0,0);return;}
#endif
    if(!lines || k>sizeof(((Image*)0)->data))return;
    Line *line=locate(key,(unsigned)k,atomic_load(&q->epoch),MATCH_ONLY);
    if(!line)return;
    // Retire this image before running the write. Keep the sequence
    // monotonic across reuse so an overlapping reader detects replacement.
    atomic_fetch_add(&line->seq,1);
    atomic_store(&line->words[0],0);
    atomic_fetch_add(&line->seq,1);
}
static void write_image(Line *line,const unsigned char *key,unsigned k,
                        const unsigned char *response,size_t n,uint64_t epoch){
    Image img={0};
    if(k+n<=sizeof img.data){
        img.epoch=epoch;
        img.key_len=k;img.reply_len=n;
        memcpy(img.data,key,k);
        memcpy(img.data+k,response,n);
    } // Large replacements invalidate any previous short value.
    uint64_t words[7];
    memcpy(words,&img,sizeof img);
    atomic_fetch_add(&line->seq,1);
    for(int i=0;i<7;i++)atomic_store(&line->words[i],words[i]);
    atomic_fetch_add(&line->seq,1);
}
// The last bulk argument of a plain SET already encodes its GET reply.
void bc_shm_store(const unsigned char *key,size_t k,const unsigned char *bulk,size_t n,uint64_t fill){
#ifdef HAS_CELLS
    if(registry){update_cell(key,k,bulk,n,fill);return;}
#endif
    if(fill || !mirror || k>sizeof(((Image*)0)->data))return;
    uint64_t epoch=atomic_load(&q->epoch);
    Line *line=locate(key,(unsigned)k,epoch,USE_VACANCY);
    if(line)write_image(line,key,(unsigned)k,bulk,n,epoch);
}
// Publish in command order before making the corresponding response visible.
// SET without options returns exactly the bytes in its value argument on GET.
static void publish(const unsigned char *p,unsigned width,const unsigned char *response,size_t n){
    unsigned k,off=key_offset(p,&k);
    if(k>46)return;
    const unsigned char *key=p+off;

    if(p[8]=='S'){
        if(n!=5||memcmp(response,"+OK\r\n",5))return;
        response=key+k+2;
        n=width-(off+k+2);
    }else if(!n||response[0]!='$'||response[1]=='-')return;
#ifdef HAS_CELLS
    if(registry){update_cell(key,k,response,n,p[8]=='G');return;}
#endif
    uint64_t epoch=atomic_load(&q->epoch);
    Line *line=locate(key,k,epoch,ALLOW_REPLACEMENT);
    write_image(line,key,k,response,n,epoch);
}
void bc_shm_reply(const unsigned char *p,size_t n,const unsigned char *input,size_t remaining){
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
        // Use the validated server copy, never reparse mutable shared input.
        if(mirror){
            if(widths[j]>remaining)bc_shm_revoke();
            else{
                publish(input,widths[j],p,w);
                input+=widths[j];remaining-=widths[j];
            }
        }
        finish(ids[j],p,w);
        p+=w;n-=w;
    }
}

// The exchange races only the producer's commit CAS. Uncommitted records
// are never consulted, even if the producer is suspended or dies mid-copy.
static unsigned draining;
static unsigned lengths[2*LOG_CAP];
static int streaming;
static uint64_t head;
int32_t bc_shm_drain(unsigned char *dst,size_t space,uint64_t owner,uint64_t idle){
#ifdef HAS_CELLS
    if(idle){
        // Never take an open grant away just because the network is quiet.
        if(!writer || opened)return -1;
        // Bound both tiny-record work and bytes before checking sockets.
        return drain_cells(dst,space,dirty-fold>64 ? fold+64 : dirty);
    }
    if(registry){close_cells();return drain_cells(dst,space,dirty);}
#endif
    if(!journal || !generation)return 0;
    uint64_t t=atomic_load(&journal->token);
    if(banks){
        if(!t)return 0;
        head=atomic_load(&banks->head);
        // Only the retained control PING may overlap the next bank.
        // Close before any unrelated event, queue command or session end.
        streaming=owner && owner==q->owner && atomic_load(&q->active)==2 &&
            !atomic_load(&q->slots[0].state) && t>head &&
            monotonic_ns()/1000000<deadline;
        if(!streaming)t=atomic_exchange(&journal->token,FROZEN);
        if(t-head>2*LOG_CAP)return -1;
        draining=t-head;
        if(streaming && draining>threshold)draining=threshold;
        if(!draining){atomic_store(&journal->token,0);return 0;}
    }else{
        if((t&255)==CLOSED)return 0;
        draining=atomic_exchange(&journal->token,generation|DRAINING)&255;
        if(!draining){atomic_store(&journal->token,generation|CLOSED);return 0;}
        if(draining>LOG_CAP)return -1;
    }
    if(space<draining*PAYLOAD)return -1;
    unsigned used=0;
    for(unsigned j=0;j<draining;j++){
        Record *r=banks?record_at(banks,head+j):&journal->log[j];
        unsigned n=atomic_load(&r->tag)&255;
        if(n>PAYLOAD)return -1;
        uint64_t words[PAYLOAD/8];
        for(unsigned i=0;i<(n+7)/8;i++)words[i]=atomic_load(&r->words[i]);
        memcpy(dst+used,words,n);
        if(!valid(dst+used,n)||dst[used+8]!='S')return -1;
        lengths[j]=n;
        used+=n;
    }
    return used;
}
int32_t bc_shm_applied(const unsigned char *data,size_t n){
#ifdef HAS_CELLS
    if(registry)return fold<dirty?3:0;
#endif
    for(unsigned i=0;i<draining;i++){
        if(lengths[i]>n)abort();
        publish(data,lengths[i],(const unsigned char*)"+OK\r\n",5);
        data+=lengths[i];n-=lengths[i];
        if(streaming && (i&15)==15)atomic_store(&banks->head,head+i+1);
    }
    if(!banks || !streaming){
        atomic_store(&journal->token,banks?0:generation|CLOSED);
        return 0;
    }
    head+=draining;
    atomic_store(&banks->head,head);
    if(atomic_load(&journal->token)>head)return 1;
    // Pair with the producer's publish then park check. Whoever claims
    // the park owes the next turn, either immediately or through the pipe.
    atomic_store(&q->parked,1);
    if(atomic_load(&q->active)!=2 || atomic_load(&q->slots[0].state) ||
       atomic_load(&journal->token)-head>=threshold){
        if(atomic_exchange(&q->parked,0))return 1;
    }
    return 2;
}
