// Force interleavings that loopback scheduling might otherwise hide.
#include "queue.c"
#include <assert.h>
#include <stdio.h>

static Lifetime model;
static unsigned char buf[65536];

int main(void) {
    lifetime = &model;
    registry = &model.registry;
    registry->count = 256;
    for (unsigned i = 0; i < 256; ++i) {
        registry->names[i].len = 1;
        registry->names[i].bytes[0] = i;
    }
    assert(index_names());
    mirror = 1;
    open_cells();
    for (unsigned i = 0; i < 256; ++i)
        atomic_store(&registry->cells[i], ((Cell)i << 64) | generation |
                     OWNED | PRESENT | CHANGED);
    assert(bc_shm_pending());
    unsigned char target = 255;
    int n = bc_shm_focus(buf, sizeof buf, &target, 1);
    assert(n > 0 && !opened && dirty == 256 && fold == 1 && changed[0] == 255);
    assert(buf[n - 10] == 255);
    assert(bc_shm_drain(buf, sizeof buf, 0, 1) > 0 && fold == 65);
    target = 250;
    assert(bc_shm_focus(buf, sizeof buf, &target, 1) == n && changed[65] == 250);
    // Repeated dependency already retired. Still advance the oldest record.
    assert(bc_shm_focus(buf, sizeof buf, &target, 1) == n && changed[66] == 64);
    assert(bc_shm_drain(buf, sizeof buf, 0, 0) == (256 - 67) * n);
    assert(!bc_shm_pending());
    unsigned seen[256] = {0};
    for (unsigned i = 0; i < 256; ++i)
        assert(changed[i] < 256 && !seen[changed[i]]++);
    puts("selective drain passed");
}
