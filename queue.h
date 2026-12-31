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
    char pad[84];
    Mailbox slots[LIMIT];
} Queue;
_Static_assert(sizeof(Mailbox)==128 && ATOMIC_INT_LOCK_FREE==2,"shared word ABI");
