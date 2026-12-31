// Linux/glibc research ABI. Only the server ever touches the mutex API.
// Its main thread holds this mutex from publication until kernel exit.
// One anonymous file per server. Never unlock, recover or recycle it.
#include <pthread.h>
#include <linux/futex.h>
#ifndef __GLIBC__
#error requires the glibc robust mutex layout
#endif
typedef struct {
    Registry registry;
    pthread_mutex_t owner;
} Lifetime;

static inline unsigned owner_word(const Lifetime *p) {
    return __atomic_load_n(&p->owner.__data.__lock, __ATOMIC_ACQUIRE);
}
