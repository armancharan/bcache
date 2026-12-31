// Build after lifetime-scan.patch. Keep the scan control in the same DSO.
#define prime_grant scan_prime
#define lifetime_put scan_put
#define write_cost scan_cost
#include "lifetime_set.c"
#undef prime_grant
#undef lifetime_put
#undef write_cost

static _Thread_local uint64_t epoch, cache_mapping;

int prime_grant(void) {
    if (!owns_mapping()) return 0;
    Lifetime *p = (Lifetime *)registry;
    if (!p->sparse) return scan_prime();
    bound = 0;
    if (cache_mapping != base_id) {
        memset(expected, 0, sizeof expected);
        cache_mapping = base_id;
    }
    epoch = atomic_load(&p->gate);
    if (!epoch) return 0;
    bound = base_id;
    return 1;
}

#ifdef TEST_COMMIT_DEATH
static int before_commit;
void stop_before_commit(int phase) { before_commit = phase; }
#define PAUSE_AT(n) do { if (before_commit == (n)) raise(SIGSTOP); } while (0)
#else
#define PAUSE_AT(n) ((void)0)
#endif

static inline int sparse_put(int hint, uint64_t id, uint64_t value) {
    uint64_t i = id - base_id;
    if (!owns_mapping() || i >= registry->count || (hint && bound != base_id))
        return REFUSED;
    Lifetime *p = (Lifetime *)registry;
    _Atomic Cell *slot = &registry->cells[i];
    uint64_t tag = hint ? epoch : atomic_load(&p->gate);
    if (!tag) return REFUSED;
    Cell prior = hint ? expected[i] : snapshot(slot);
    uint64_t flags = tag | OWNED | CHANGED | PRESENT;
    if ((uint64_t)prior != flags) {
        // Snapshot BEFORE validating. A close after validation stamps the
        // cell even if this writer is killed or suspended before its CAS.
        if (hint) prior = snapshot(slot);
        PAUSE_AT(1);
        atomic_fetch_or(&p->touched[i / 64], UINT64_C(1) << (i % 64));
        if (atomic_load(&p->gate) != tag) return REFUSED;
        PAUSE_AT(2);
    }
    Cell next = ((Cell)value << 64) | flags;
    int result = commit(slot, prior, next);
    if (hint && result == COMMITTED) expected[i] = next;
    return result;
}

int lifetime_put(int hint, uint64_t id, uint64_t value) {
    if (!owns_mapping()) return REFUSED;
    return ((Lifetime *)registry)->sparse ? sparse_put(hint, id, value)
                                          : scan_put(hint, id, value);
}

uint64_t write_cost(int kind, const uint64_t *ids, const uint64_t *values,
                    unsigned n) {
    if (!((Lifetime *)registry)->sparse || (kind != HINT && kind != FRESH))
        return scan_cost(kind, ids, values, n);
    uint64_t start = now();
    if (kind == HINT) {
        for (unsigned i = 0; i < n; ++i)
            assert(sparse_put(1, ids[i], values[i]) == COMMITTED);
    } else {
        for (unsigned i = 0; i < n; ++i)
            assert(sparse_put(0, ids[i], values[i]) == COMMITTED);
    }
    return now() - start;
}
