#include <stdatomic.h>
#include <stdint.h>
#define LIMIT 512
#define GROUP 64
#define PAYLOAD 120
typedef struct {
    _Atomic uint32_t state; // client publishes 1, server publishes 2
    uint32_t length;
    unsigned char bytes[PAYLOAD];
} Mailbox;
#define WAKE_VERSION 0x57414b31u
#define NOTIFY_VERSION 0x57414b34u
#define ADAPTIVE (UINT32_MAX-1)
typedef struct {
    _Atomic uint32_t active;
    uint32_t clients, cap;
    uint32_t groups, commands;
    _Atomic uint32_t parked;
    uint64_t owner;
    uint32_t spin_ns; // UINT32_MAX keeps polling
    uint32_t wake_version;
    uint32_t waits;
    uint32_t direct;
    _Atomic uint64_t epoch,until_ms;
    char pad[64];
    Mailbox slots[LIMIT];
} Queue;
_Static_assert(sizeof(Mailbox)==128 && ATOMIC_INT_LOCK_FREE==2,"shared word ABI");

// Optional extension for one trusted launcher. A collision is always a miss.
// Only the server writes lines. Every shared word is atomic, including the
// payload, so a failed optimistic copy never races a non-atomic writer.
#define LINES 4096
typedef struct { uint64_t epoch; unsigned char key_len,reply_len,data[46]; } Image;
typedef struct { _Atomic uint64_t seq,words[7]; } Line;
typedef struct { Queue queue; Line lines[LINES]; } Shared;
_Static_assert(sizeof(Line)==64 && sizeof(Image)==56 && ATOMIC_LLONG_LOCK_FREE==2,"read ABI");
static inline unsigned bucket(const unsigned char *p,unsigned n){
    uint32_t h=2166136261u;
    while(n--)h=(h^*p++)*16777619u;
    return (h^(h>>16))&(LINES-1);
}
// Called only for validated canonical GET/SET frames.
static inline unsigned key_offset(const unsigned char *p,unsigned *len){
    unsigned i=14,n=0;
    while(p[i]!='\r')n=n*10+p[i++]-'0';
    *len=n;
    return i+2;
}

#include <string.h>
// An opt-in extension for one SET producer. The low byte is a committed
// prefix length or a closed state. Never reuse a generation across grants.
enum { LOG_CAP=128, DRAINING=254, CLOSED=255 };
typedef struct {
    _Atomic uint64_t tag, words[PAYLOAD/8];
} Record;
typedef struct {
    Shared shared;
    _Atomic uint64_t token;
    Record log[LOG_CAP];
} Writable;

// Optional second bank. The producer advances token, the server advances
// head only after applying the writes and publishing their mirror images.
#define FROZEN UINT64_MAX
typedef struct {
    Writable base;
    Record second[LOG_CAP];
    _Atomic uint64_t head;
    uint64_t threshold;
} DoubleLog;
static inline Record *record_at(DoubleLog *d,uint64_t pos){
    unsigned j=pos%(2*LOG_CAP);
    return j<LOG_CAP ? &d->base.log[j] : &d->second[j-LOG_CAP];
}
// A request must be one complete plain GET or SET, never a pipeline.
static inline int valid(const unsigned char *p,unsigned n){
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

// Independent layout for a fixed set of names. Each cell is one atomic
// snapshot: low word = grant generation and flags, high word = eight bytes.
#if defined(__aarch64__) && defined(__APPLE__)
#define HAS_CELLS 1
typedef unsigned __int128 Cell;
_Static_assert(__atomic_always_lock_free(16,0),"atomic cell ABI");
enum { KEYS=256, KEY_BYTES=32, OWNED=1, PRESENT=2, CHANGED=4 };
typedef struct { unsigned char len,bytes[KEY_BYTES]; } Name;
typedef struct {
    Queue queue;
    unsigned count;
    Name names[KEYS];
    _Atomic Cell cells[KEYS];
} Registry;

// Only the server allocates. External references hold a publication
// serial (38 bits), word index (13 bits), and byte length (13 bits).
enum { EXTERNAL=8, POOL_WORDS=8192, MAX_BYTES=4096, FIELD_BITS=13, FIELD_MASK=8191 };
typedef struct {
    Registry base;
    _Atomic Cell words[POOL_WORDS];
} BytePool;
// Only the producer writes staging pages. A pending reference is
// EXTERNAL|CHANGED and uses a 64-byte block index instead of a word index.
// One extra page permits copy-on-write when 256 x 512 bytes are live.
enum { PAGE_BLOCKS=64, STAGE_PAGES=33, STAGE_BLOCKS=PAGE_BLOCKS*STAGE_PAGES };
typedef struct {
    BytePool base;
    _Atomic Cell stage[STAGE_BLOCKS*4];
} WritePool;
_Static_assert(sizeof(WritePool)!=sizeof(Writable) && sizeof(WritePool)!=sizeof(DoubleLog)
               && sizeof(WritePool)!=sizeof(Shared),"distinct writable mapping");
_Static_assert(sizeof(BytePool)<sizeof(Shared),"mapping discrimination");
#endif
