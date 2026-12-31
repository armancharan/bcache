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
