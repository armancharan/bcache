// Isolated direct SET trial, built after lifetime-set.patch.
#include "lifetime.c"

enum { UNKNOWN = -1, REFUSED = 0, COMMITTED = 1 };
enum { CLOCKED, FRESH, HINT, STORE_ONLY };
static _Thread_local Cell expected[KEYS];
static _Thread_local uint64_t bound;

static inline int owns_mapping(void) {
    return owner_tid && registry && mapped_size == sizeof(Lifetime) &&
           owner_word((Lifetime *)registry) == owner_tid;
}

// Request a grant on the next eligible inline PING. No waiting on writers.
int request_grant(void) {
    if (!owns_mapping())
        return 0;
    atomic_store(&((Lifetime *)registry)->request, 1);
    return 1;
}

// One trusted producer. Capture the exact images once per grant. Each
// successful commit supplies the next expectation. No retry on mismatch.
int prime_grant(void) {
    bound = 0;
    if (!owns_mapping())
        return 0;
    for (unsigned i = 0; i < registry->count; ++i) {
        expected[i] = snapshot(&registry->cells[i]);
        if (!(expected[i] & OWNED))
            return 0;
    }
    bound = base_id;
    return 1;
}

#ifdef TEST_COMMIT_DEATH
#include <signal.h>
static int pause_after;
void stop_after_commit(void) { pause_after = 1; }
#endif

static inline int commit(_Atomic Cell *slot, Cell prior, Cell next) {
    if (!atomic_compare_exchange_strong(slot, &prior, next))
        return REFUSED;
#ifdef TEST_COMMIT_DEATH
    if (pause_after)
        raise(SIGSTOP);
#endif
    // Death racing publication leaves an unknown result. Don't retry.
    return owner_word((Lifetime *)registry) == owner_tid ? COMMITTED : UNKNOWN;
}

static inline int put(int hint, uint64_t id, uint64_t value) {
    uint64_t index = id - base_id;
    if (!owns_mapping() || index >= registry->count ||
        (hint && bound != base_id))
        return REFUSED;
    _Atomic Cell *slot = &registry->cells[index];
    Cell prior = hint ? expected[index] : snapshot(slot);
    if (!(prior & OWNED))
        return REFUSED;
    Cell next = ((Cell)value << 64) | (uint64_t)prior | CHANGED | PRESENT;
    int result = commit(slot, prior, next);
    if (hint && result == COMMITTED)
        expected[index] = next;
    return result;
}

int lifetime_put(int hint, uint64_t id, uint64_t value) {
    return put(hint, id, value);
}

// A deliberately incomplete lower-level control on private scratch words.
// It cannot commit data or race a real server.
static _Atomic uint64_t scratch[KEYS];

static inline __attribute__((always_inline)) uint64_t run_writes(
    int kind, const uint64_t *ids, const uint64_t *values, unsigned n) {
    uint64_t start = now();
    for (unsigned i = 0; i < n; ++i) {
        if (kind == STORE_ONLY) {
            unsigned long k = ids[i] - base_id;
            assert(k < KEYS);
            atomic_store_explicit(&scratch[k], values[i], memory_order_release);
        } else if (kind == CLOCKED) {
            assert(set8(ids[i], values[i]));
        } else {
            assert(put(kind == HINT, ids[i], values[i]) == COMMITTED);
        }
    }
    return now() - start;
}

uint64_t write_cost(int kind, const uint64_t *ids, const uint64_t *values,
                    unsigned n) {
    switch (kind) {
    case CLOCKED: return run_writes(CLOCKED, ids, values, n);
    case FRESH: return run_writes(FRESH, ids, values, n);
    case HINT: return run_writes(HINT, ids, values, n);
    case STORE_ONLY: return run_writes(STORE_ONLY, ids, values, n);
    default: abort();
    }
}
