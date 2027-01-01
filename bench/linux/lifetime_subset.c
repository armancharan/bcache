// Build with lifetime-subset.patch. Reuse the unmodified commit and read paths.
#define request_grant original_request
#include "lifetime_set.c"
#undef request_grant

// One trusted producer, only one outstanding request. A null list requests
// the original grant for all registered handles. Never widen an invalid list.
int request_subset(const uint64_t *ids, unsigned n) {
    if (!owns_mapping() || n > KEYS || (!ids != !n)) return 0;
    uint64_t mask[KEYS/64] = {0};
    for (unsigned j = 0; j < n; j++) {
        uint64_t i = ids[j] - base_id;
        if (i >= registry->count) return 0;
        mask[i/64] |= UINT64_C(1) << (i%64);
    }
    Lifetime *p = (Lifetime *)registry;
    for (unsigned w = 0; w < KEYS/64; w++)
        atomic_store_explicit(&p->mask[w], mask[w], memory_order_relaxed);
    return original_request();
}

int request_grant(void) { return request_subset(NULL, 0); }

int prime_subset(const uint64_t *ids, unsigned n) {
    bound = 0;
    if (!owns_mapping() || !ids || !n || n > KEYS) return 0;
    for (unsigned j = 0; j < n; j++) {
        uint64_t i = ids[j] - base_id;
        if (i >= registry->count) return 0;
        expected[i] = snapshot(&registry->cells[i]);
        if (!(expected[i] & OWNED)) return 0;
    }
    // Unselected cached images are unowned or carry a stale generation.
    // A new mapping also starts with every unselected cell unowned.
    bound = base_id;
    return 1;
}
