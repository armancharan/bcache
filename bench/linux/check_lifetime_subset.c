// Measure the actual server routines with cache-hot cells, no socket or
// producer contention. Writes and correctness checks are outside the clock.
#include "queue.c"
#include <assert.h>
#include <stdio.h>

static Lifetime model;
int main(void) {
    lifetime = &model;
    registry = &model.registry;
    count = registry->count = KEYS;
    unsigned sizes[] = {0, 1, 16, 256};
    printf("mapping %zu\n", sizeof model);
    for (unsigned block = 0; block < 31; block++)
        for (unsigned j = 0; j < 4; j++)
            for (unsigned m = 0; m < 2; m++) {
                unsigned limited = m ^ (block & 1);
                generation = 0;
                reset_cells();
                unsigned n = sizes[j];
                uint64_t mask[KEYS/64] = {0};
                if (limited) {
                    for (unsigned k = 0; k < (n ? n : 1); k++) {
                        unsigned i = (k * 73 + 255) % KEYS;
                        mask[i/64] |= UINT64_C(1) << (i%64);
                    }
                }
                for (unsigned w = 0; w < KEYS/64; w++)
                    atomic_store(&model.mask[w], mask[w]);
                uint64_t opening = 0, closing = 0;
                for (unsigned rep = 0; rep < 200; rep++) {
                    uint64_t start = ticks();
                    open_cells();
                    opening += ticks() - start;
                    for (unsigned k = 0; k < n; k++) {
                        unsigned i = (k * 73 + 255) % KEYS;
                        assert(atomic_load(&registry->cells[i]) & OWNED);
                        atomic_store(&registry->cells[i], ((Cell)i << 64) | generation |
                                     OWNED | PRESENT | CHANGED);
                    }
                    start = ticks();
                    close_cells();
                    closing += ticks() - start;
                    assert(dirty == n);
                    for (unsigned k = 0; k < n; k++) {
                        unsigned i = changed[k];
                        assert(!k || changed[k-1] < i);
                        Cell image = atomic_load(&registry->cells[i]);
                        assert((image >> 64) == i && (image & 15) == PRESENT);
                    }
                    fold = dirty;
                }
                printf("server %u %u %u %llu %llu\n",block,limited,n,
                       (unsigned long long)opening,(unsigned long long)closing);
            }
}
