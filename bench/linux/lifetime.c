// Dedicated launcher client. Borrow the ordinary client for registration,
// the timed baseline and the exact same 128-bit snapshot implementation.
#include "bench/local/client.c"
#include "lifetime.h"
#include <assert.h>
#include <sys/stat.h>
#ifdef NDEBUG
#error requires assertions
#endif

static unsigned owner_tid;
int lifetime_attach(int fd) {
    struct stat st;
    if (registry || fstat(fd, &st) || st.st_size != 0)
        return -1;
    owner_tid = 0;
    return map_cells(fd, sizeof(Lifetime));
}

// Called only after the server's initial handshake. No concurrent attach,
// detach or rebind. The launcher waits for readers before unmapping.
int lifetime_bind(unsigned tid) {
    if (!tid || tid > FUTEX_TID_MASK || owner_tid || !registry ||
        mapped_size != sizeof(Lifetime) || atomic_load(&q->active) != 2 ||
        owner_word((Lifetime *)registry) != tid)
        return 0;
    sealed = 1;
    owner_tid = tid;
    return 1;
}

static inline int read_owned(uint64_t id, uint64_t *value) {
    uint64_t index = id - base_id;
    if (!owner_tid || !registry || mapped_size != sizeof(Lifetime) ||
        index >= registry->count)
        return 0;
    Cell image = snapshot(&registry->cells[index]);
    if (!(image & PRESENT) || owner_word((Lifetime *)registry) != owner_tid)
        return 0;
    *value = image >> 64;
    return 1;
}

int lifetime_read(uint64_t id, uint64_t *value) {
    return read_owned(id, value);
}

int lifetime_dead(void) {
    return registry && mapped_size == sizeof(Lifetime) &&
           (owner_word((Lifetime *)registry) & FUTEX_OWNER_DIED) != 0;
}

uint64_t lifetime_cost(int owned, const uint64_t *ids, const uint64_t *expected,
                       unsigned n) {
    uint64_t start = now(), value;
    if (owned) {
        for (unsigned i = 0; i < n; i++)
            assert(read_owned(ids[i], &value) && value == expected[i]);
    } else {
        for (unsigned i = 0; i < n; i++)
            assert(get8(ids[i], &value) && value == expected[i]);
    }
    return now() - start;
}
