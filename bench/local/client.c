#include <libproc.h>
#include <mach/mach_time.h>
#include <poll.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <time.h>
static uint64_t now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
int usage(int pid, uint64_t *out) {
  struct rusage_info_v2 r;
  if (proc_pid_rusage(pid, RUSAGE_INFO_V2, (rusage_info_t *)&r))
    return -1;
  mach_timebase_info_data_t tb;
  mach_timebase_info(&tb);
  out[0] = (r.ri_user_time + r.ri_system_time) * tb.numer / tb.denom;
  out[1] = r.ri_phys_footprint;
  out[2] = r.ri_resident_size;
  return 0;
}
#include "queue.h"
#include <sys/mman.h>
#include <unistd.h>
static Queue *q;
#include <errno.h>
static int control, wake_fd, mode;
static _Atomic unsigned probes;
void transport(int fd, int method) {
  wake_fd = fd;
  mode = method;
}
unsigned waits(void) { return q->waits; }
unsigned socket_wakes(void) { return probes; }
static uint32_t delay = 5000;
static _Atomic unsigned wakes, errors;
void config(int fd, int spin_ns) {
  control = fd;
  delay = (uint32_t)spin_ns;
}
int wake_count(void) { return wakes; }
int failed(void) { return errors; }
int sleeping(void) { return atomic_load(&q->parked); }

#ifdef HAS_CELLS
static Registry *registry;
static BytePool *pool;
static WritePool *writer;
static uint64_t stage_generation, revision, occupied[STAGE_PAGES];
static unsigned cursor;
static uint64_t base_id;
static int sealed;
static unsigned short by_name[2 * KEYS];
#endif
static Writable *journal;
static DoubleLog *banks;
static unsigned threshold, budget;
// Producer-local. Repeated grant revocation signals competing work. Until
// the next session, cap pending writes at one bank and skip early wakes.
static unsigned interruptions;
static int committed;
static size_t mapped_size;
static int map_file(int fd, size_t size) {
  if (ftruncate(fd, size))
    return -1;
  q = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
  if (q == MAP_FAILED)
    return -1;
  // The server fills each payload word before publishing its location.
  // Leave unused pages untouched in a fresh mapping.
  size_t header = size;
#ifdef HAS_CELLS
  if (size == sizeof(BytePool) || size == sizeof(WritePool))
    header = offsetof(BytePool, words);
#endif
  memset(q, 0, header);
  mapped_size = size;
  banks = size == sizeof(DoubleLog) ? (DoubleLog *)q : NULL;
  journal = (size == sizeof(Writable) || banks) ? (Writable *)q : NULL;
  return size;
}
int attach(int fd) { return map_file(fd, sizeof(Shared)); }
int attach_log(int fd) { return map_file(fd, sizeof(Writable)); }
int attach_double(int fd, unsigned mark, unsigned wait) {
  if (!mark || mark > LOG_CAP || wait > 100000)
    return -1;
  int n = map_file(fd, sizeof(DoubleLog));
  if (n > 0) {
    banks->threshold = threshold = mark;
    budget = wait;
  }
  return n;
}
#ifdef HAS_CELLS
static int map_cells(int fd, size_t size) {
  if (base_id > UINT64_MAX - 2 * KEYS)
    return -1;
  int n = map_file(fd, size);
  if (n > 0) {
    registry = (Registry *)q;
    writer = size == sizeof(WritePool) ? (WritePool *)q : NULL;
    // Fault the bounded producer workspace in at attachment. The read
    // mirror remains demand-paged. Only this optional mapping pays for it.
    if (writer)
      memset(writer->stage, 0, sizeof writer->stage);
    stage_generation = revision = 0;
    pool = (size == sizeof(BytePool) || writer) ? (BytePool *)q : NULL;
    base_id += KEYS;
    sealed = 0;
    memset(by_name, 0, sizeof by_name);
  }
  return n;
}
int attach_cells(int fd) { return map_cells(fd, sizeof(Registry)); }
int attach_writer(int fd) { return map_cells(fd, sizeof(WritePool)); }
int attach_pool(int fd) { return map_cells(fd, sizeof(BytePool)); }
uint64_t register_name(const unsigned char *key, unsigned k) {
  if (!registry || sealed || k > KEY_BYTES)
    return 0;
  unsigned slot = bucket(key, k) % (2 * KEYS);
  while (by_name[slot]) {
    unsigned i = by_name[slot] - 1;
    Name *name = &registry->names[i];
    if (name->len == k && !memcmp(name->bytes, key, k))
      return base_id + i;
    slot = (slot + 1) % (2 * KEYS);
  }
  unsigned i = registry->count;
  if (i == KEYS)
    return 0;
  by_name[slot] = i + 1;
  registry->names[i].len = k;
  memcpy(registry->names[i].bytes, key, k);
  registry->count++;
  return base_id + i;
}
// A fresh mapping can bind fixed-width names with a single FFI call.
// Duplicate names return the same ID, including exact hash collisions.
int register_batch(const unsigned char *keys, unsigned count, unsigned width,
                   uint64_t *ids) {
  if (!registry || sealed || registry->count || !count || count > KEYS ||
      width > KEY_BYTES)
    return -1;
  for (unsigned i = 0; i < count; i++)
    ids[i] = register_name(keys + i * width, width);
  return 0;
}
#endif
void detach(void) {
#ifdef HAS_CELLS
  registry = NULL;
  pool = NULL;
  writer = NULL;
#endif
  banks = NULL;
  munmap(q, mapped_size);
  journal = NULL;
}
void begin_run(int n, int cap, uint64_t owner) {
#ifdef HAS_CELLS
  sealed = 1;
#endif
  interruptions = committed = 0;
  q->owner = owner;
  wakes = errors = probes = 0;
  q->waits = 0;
  q->wake_version = mode ? NOTIFY_VERSION : WAKE_VERSION;
  q->spin_ns = delay;
  atomic_store(&q->parked, 0);
  q->clients = n;
  q->cap = cap;
  q->commands = q->groups = 0;
  atomic_store_explicit(&q->active, 1, memory_order_release);
}
static void ring(void) {
  ssize_t n;
  do {
    n = write(wake_fd, "!", 1);
  } while (n < 0 && errno == EINTR);
  // A full pipe already contains a pending event.
  if (n != 1 && errno != EAGAIN)
    errors++;
}
void end_run(void) {
  atomic_store(&q->active, 0);
  if (mode && atomic_exchange(&q->parked, 0))
    ring();
}
int groups(void) { return q->groups; }
int commands(void) { return q->commands; }
static void submit(Mailbox *m, const char *data, int width) {
  memcpy(m->bytes, data, width);
  m->length = width;
  atomic_store_explicit(&m->state, 1, memory_order_seq_cst);
  if (delay != UINT32_MAX && atomic_load(&q->parked) &&
      atomic_exchange(&q->parked, 0)) {
    if (mode) {
      ring();
      wakes++;
      return;
    }
    probes++;
    // Only the producer that claimed a park sends a wake. The server
    // has already read the previous PING before publishing that park.
    char ack[7];
    if (send(control, "PING\r\n", 6, 0) != 6 ||
        recv(control, ack, 7, MSG_WAITALL) != 7 ||
        memcmp(ack, "+PONG\r\n", 7)) {
      errors++;
      return;
    }
    wakes++;
  }
}
int shared(int offset, int n, int rounds, char *req, int width, char *resp,
           int size, uint64_t *ns) {
  if (n <= 0 || offset < 0 || offset + n > LIMIT || width > PAYLOAD ||
      size > PAYLOAD)
    return 5;
  uint64_t start[n], limit = now() + 1000000000;
  int index[n], left = n;
  for (int i = 0; i < n; i++) {
    index[i] = i;
    start[i] = now();
    submit(&q->slots[offset + i], req + i * width, width);
  }
  while (left) {
    if (now() > limit)
      return 2;
    for (int i = 0; i < n; i++) {
      int j = index[i];
      if (j >= n * rounds)
        continue;
      Mailbox *m = &q->slots[offset + i];
      if (atomic_load_explicit(&m->state, memory_order_acquire) != 2)
        continue;
      ns[j] = now() - start[i];
      if (m->length != size || memcmp(m->bytes, resp + size * j, size))
        return 3;
      j += n;
      index[i] = j;
      if (j >= n * rounds) {
        left--;
        atomic_store_explicit(&m->state, 0, memory_order_release);
        continue;
      }
      start[i] = now();
      submit(m, req + j * width, width);
    }
  }
  return 0;
}
// Single producer example. The caller supplies a PAYLOAD-byte output buffer.
int one(const char *wire, int width, char *out) {
  if (width <= 0 || width > PAYLOAD)
    return -1;
  Mailbox *m = &q->slots[0];
  if (atomic_load_explicit(&m->state, memory_order_acquire) != 0)
    return -1;
  submit(m, wire, width);
  uint64_t deadline = now() + 1000000000;
  unsigned checks = 0;
  while (atomic_load_explicit(&m->state, memory_order_acquire) != 2)
    if ((++checks & 31) == 0 && now() > deadline)
      return -1;
  unsigned size = m->length;
  if (size > PAYLOAD)
    return -1;
  memcpy(out, m->bytes, size);
  atomic_store_explicit(&m->state, 0, memory_order_release);
  return (int)size;
}
void enable(int on) { q->direct = on; }
int index_for(const unsigned char *k, unsigned n) { return bucket(k, n); }
// Only one producer may stage a record. A lost CAS commits nothing.
static int live(void) {
  return atomic_load(&q->active) == 2 &&
         clock_gettime_nsec_np(CLOCK_MONOTONIC) / 1000000 <
             atomic_load(&q->until_ms);
}
#ifdef HAS_CELLS
// Compare Clang's inline CMPXCHG16B with the CPU-dispatched atomic load
// from GNU libatomic. Keep grant checks and the publishing CAS identical.
#if defined(__linux__) && defined(__x86_64__) && defined(BC_DISPATCH_LOAD)
extern Cell load16(const volatile void *, int) __asm__("__atomic_load_16");
static inline Cell snapshot(_Atomic Cell *slot) {
  return load16(slot, __ATOMIC_SEQ_CST);
}
#else
static inline Cell snapshot(_Atomic Cell *slot) { return atomic_load(slot); }
#endif
// Equivalent to floor(t / 1e6) < deadline, including UINT64_MAX.
static inline int before_ms_deadline(uint64_t t, uint64_t deadline) {
  return deadline > UINT64_MAX / 1000000 || t < deadline * 1000000;
}

// IDs are scoped to this launcher and mapping. No slot reuse.
static inline int get8(uint64_t id, uint64_t *value) {
  unsigned long index = id - base_id;
  if (!registry || index >= registry->count || atomic_load(&q->active) != 2)
    return 0;
  Cell image = snapshot(&registry->cells[index]);
  if (!(image & PRESENT) || atomic_load(&q->active) != 2)
    return 0;
  // Check the deadline after taking the snapshot. A reader descheduled
  // before the load must not accept a cell from an expired session.
  uint64_t deadline = atomic_load(&q->until_ms);
  if (!before_ms_deadline(clock_gettime_nsec_np(CLOCK_MONOTONIC), deadline))
    return 0;
  *value = image >> 64;
  return 1;
}
// Caller owns the mapping and keeps this burst open until return.
// Independent snapshots, never a transaction. Discard all output on miss.
int registered_read_many(const uint64_t *ids, uint64_t *out, unsigned n) {
  if (!registry || !n || n > KEYS || atomic_load(&q->active) != 2)
    return 0;
  for (unsigned i = 0; i < n; i++) {
    uint64_t index = ids[i] - base_id;
    if (index >= registry->count)
      return 0;
    Cell image = snapshot(&registry->cells[index]);
    if (!(image & PRESENT))
      return 0;
    out[i] = image >> 64;
  }
  // Reject even a batch that expired partway through.
  return live();
}

// One producer owns the bitmap for a whole grant. Neither readers nor
// the server wait for an allocation. Never overwrite the current image.
static uint64_t run_mask(unsigned len) {
  return UINT64_MAX >> (63 - (len - 1) / 64);
}
static void release_stage(Cell image) {
  if ((image & (EXTERNAL | CHANGED)) != (EXTERNAL | CHANGED))
    return;
  uint64_t ref = image >> 64;
  unsigned len = ref & FIELD_MASK, block = (ref >> FIELD_BITS) & FIELD_MASK;
  if (len)
    occupied[block / 64] &= ~(run_mask(len) << (block % 64));
}

static int reserve_stage(unsigned len) {
  if (!len)
    return 0;
  uint64_t mask = run_mask(len);
  unsigned n = (len + 63) / 64;
  for (unsigned j = 0; j < STAGE_PAGES; j++) {
    unsigned page = (cursor + j) % STAGE_PAGES;
    uint64_t used = occupied[page];
    if (used == UINT64_MAX)
      continue;
    unsigned bit = __builtin_ctzll(~used);
    while (bit + n <= 64) {
      uint64_t overlap = used & (mask << bit);
      if (!overlap) {
        occupied[page] = used | (mask << bit);
        cursor = page;
        return page * 64 + bit;
      }
      bit = 64 - __builtin_clzll(overlap);
    }
  }
  return -1;
}

static inline int set8(uint64_t id, uint64_t value) {
  unsigned long index = id - base_id;
  if (!registry || index >= registry->count || !live())
    return 0;
  _Atomic Cell *slot = &registry->cells[index];
#if defined(BC_SET_GUESS) && defined(__x86_64__) && defined(__linux__)
  // Only the full CAS below can authorize a write. Even a torn guess
  // cannot commit against a different cell or release its staging area.
  uint64_t low, high;
  __asm__ volatile("movq (%2), %0; movq 8(%2), %1"
                   : "=&r"(low), "=&r"(high) : "r"(slot) : "memory");
  Cell prior = ((Cell)high << 64) | low;
#else
  Cell prior = snapshot(slot);
#endif
  if (!(prior & OWNED))
    return 0;
  Cell next = ((Cell)value << 64) | ((uint64_t)prior & ~(uint64_t)EXTERNAL) |
              CHANGED | PRESENT;
  if (!atomic_compare_exchange_strong(slot, &prior, next))
    return 0;
  release_stage(prior);
  return 1;
}
// One atomic compare-exchange publishes a complete, volatile replacement. A
// failed CAS means nothing committed, even if the next grant is open.
int registered_set_bytes(uint64_t id, const unsigned char *p, unsigned len) {
  uint64_t index = id - base_id;
  if (!writer || index >= registry->count || len > MAX_BYTES)
    return 0;
  if (len == 8) {
    uint64_t value;
    memcpy(&value, p, 8);
    return set8(id, value);
  }
  if (!live() || revision == (UINT64_MAX >> (2 * FIELD_BITS)))
    return 0;
  _Atomic Cell *slot = &registry->cells[index];
  Cell prior = snapshot(slot);
  if (!(prior & OWNED))
    return 0;
  uint64_t grant = (uint64_t)prior & ~UINT64_C(15);
  if (grant != stage_generation) {
    memset(occupied, 0, sizeof occupied);
    cursor = 0;
    stage_generation = grant;
  }
  int block = reserve_stage(len);
  if (block < 0)
    return 0;
  _Atomic Cell *dst = writer->stage + block * 4;
  // Pair with the reader fence. Anyone observing reused bytes must
  // observe retirement of the old reference on the final check.
  atomic_thread_fence(memory_order_release);
  for (unsigned j = 0; j < len / 16; j++) {
    Cell v;
    memcpy(&v, p + 16 * j, 16);
    atomic_store_explicit(dst + j, v, memory_order_relaxed);
  }
  if (len % 16) {
    Cell v = 0;
    memcpy(&v, p + (len & ~15u), len % 16);
    atomic_store_explicit(dst + len / 16, v, memory_order_relaxed);
  }
  uint64_t ref =
      (++revision << (2 * FIELD_BITS)) | ((uint64_t)block << FIELD_BITS) | len;
  Cell next = ((Cell)ref << 64) | grant | OWNED | CHANGED | EXTERNAL;
  if (!atomic_compare_exchange_strong(slot, &prior, next)) {
    release_stage(next);
    return 0;
  }
  release_stage(prior);
  return 1;
}
int registered_read(uint64_t id, uint64_t *out) { return get8(id, out); }
int registered_write(uint64_t id, uint64_t value) { return set8(id, value); }
// Observe staging without sending a command that would force a drain.
// Sample only during a quiescent test of external values.
int staged_count(void) {
  if (!writer)
    return -1;
  int n = 0;
  for (unsigned i = 0; i < registry->count; ++i)
    n += (atomic_load(&registry->cells[i]) & (EXTERNAL | CHANGED)) ==
         (EXTERNAL | CHANGED);
  return n;
}
int ready8(uint64_t id) {
  return registry && id - base_id < registry->count && live() &&
         (atomic_load(&registry->cells[id - base_id]) & OWNED);
}
#endif

static int interrupted_grant(void) {
  if (banks && committed && interruptions < 2)
    interruptions++;
  committed = 0;
  return 0;
}

int direct_set(const unsigned char *p, int n) {
  if (!journal || n < 1 || n > PAYLOAD || !valid(p, n) || p[8] != 'S')
    return 0;
  uint64_t t = atomic_load(&journal->token);
  unsigned j = t & 255;
  if (!t || (banks ? t == FROZEN : j >= LOG_CAP) || !live())
    return interrupted_grant();
  if (banks && interruptions == 2 && t - atomic_load(&banks->head) >= LOG_CAP)
    return 0;
  if (banks && t - atomic_load(&banks->head) >= 2 * LOG_CAP) {
    if (!budget) {
      committed = 0;
      return 0;
    }
    uint64_t until = now() + budget;
    while (t - atomic_load(&banks->head) >= 2 * LOG_CAP) {
      if (atomic_load(&journal->token) != t)
        return interrupted_grant();
      if (now() >= until) {
        committed = 0;
        return 0;
      }
    }
    if (!live())
      return 0;
  }
  unsigned k, off = key_offset(p, &k);
  Record *r = banks ? record_at(banks, t) : &journal->log[j];
  uint64_t words[PAYLOAD / 8] = {0};
  memcpy(words, p, n);
  for (unsigned i = 0; i < (n + 7u) / 8; i++)
    atomic_store(&r->words[i], words[i]);
  atomic_store(&r->tag, (bucket(p + off, k) << 8) | n);
  if (!atomic_compare_exchange_strong(&journal->token, &t, t + 1))
    return interrupted_grant();
  if (banks)
    committed = 1;
  if (banks && interruptions < 2 &&
      t + 1 - atomic_load(&banks->head) >= threshold &&
      atomic_load(&q->parked) && atomic_exchange(&q->parked, 0)) {
    ring();
    wakes++;
  }
  return 1;
}

// Search newest first. The token must still match after either a log hit
// or a mirror hit. Recycled records may be changing during the copy.
static int overlay(uint64_t t, const unsigned char *key, unsigned k,
                   char *out) {
  unsigned hash = bucket(key, k);
  uint64_t head = banks ? atomic_load(&banks->head) : 0;
  uint64_t count = banks ? t - head : (t & 255);
  if (count > 2 * LOG_CAP)
    return -1;
  for (unsigned j = count; j > 0; j--) {
    Record *r = banks ? record_at(banks, head + j - 1) : &journal->log[j - 1];
    unsigned tag = atomic_load(&r->tag);
    if ((tag >> 8) != hash)
      continue;
    unsigned n = tag & 255;
    if (n > PAYLOAD)
      return -1;
    uint64_t words[PAYLOAD / 8];
    for (unsigned i = 0; i < (n + 7) / 8; i++)
      words[i] = atomic_load(&r->words[i]);
    const unsigned char *p = (const unsigned char *)words;
    if ((banks && atomic_load(&banks->head) > head + j - 1) ||
        atomic_load(&journal->token) != t || !valid(p, n) || p[8] != 'S')
      return -1;
    unsigned len, off = key_offset(p, &len);
    if (k != len || memcmp(key, p + off, k))
      continue;
    unsigned start = off + k + 2;
    memcpy(out, p + start, n - start);
    return n - start;
  }
  return 0;
}
// Zero means consult the authoritative queue. One probe, no retry or spin.
int probe(const unsigned char *p, int n, char *out) {
#ifdef HAS_CELLS
  if (registry)
    return 0; // byte-oriented callers must consult the queue
#endif
  if (!q->direct || n < 19 || n > PAYLOAD ||
      memcmp(p, "*2\r\n$3\r\nGET\r\n$", 14))
    return 0;
  unsigned k = 0, i = 14;
  while (i < (unsigned)n && p[i] >= '0' && p[i] <= '9') {
    k = k * 10 + p[i++] - '0';
    if (k > 46)
      return 0;
  }
  if (i == 14 || (i > 15 && p[14] == '0') || i + k + 4 != (unsigned)n ||
      memcmp(p + i, "\r\n", 2) || memcmp(p + n - 2, "\r\n", 2))
    return 0;
  const unsigned char *key = p + i + 2;
  uint64_t t = journal ? atomic_load(&journal->token) : 0;
  if (journal && (banks ? t != 0 : (t & 255) != CLOSED)) {
    if (banks ? t == FROZEN : (t & 255) > LOG_CAP)
      return 0;
    int found = overlay(t, key, k, out);
    if (found)
      return found > 0 && live() ? found : 0;
  }
  Line *first = &((Shared *)q)->lines[bucket(key, k) & ~1u];
  for (int way = 0; way < 2; way++) {
    Line *line = first + way;
    uint64_t seq = atomic_load(&line->seq);
    if (!seq || (seq & 1))
      continue;
    uint64_t words[7];
    for (int j = 0; j < 7; j++)
      words[j] = atomic_load(&line->words[j]);
    Image img;
    memcpy(&img, words, sizeof img);
    if (img.key_len != k || !img.reply_len ||
        k + img.reply_len > sizeof img.data || memcmp(img.data, key, k) ||
        (journal && atomic_load(&journal->token) != t) ||
        atomic_load(&line->seq) != seq || atomic_load(&q->active) != 2 ||
        atomic_load(&q->epoch) != img.epoch ||
        clock_gettime_nsec_np(CLOCK_MONOTONIC) / 1000000 >=
            atomic_load(&q->until_ms))
      continue;
    memcpy(out, img.data + k, img.reply_len);
    return img.reply_len;
  }
  return 0;
}
int measure(int n, unsigned char *req, int w, char *resp, int z, uint64_t *ns,
            int gap) {
  int hits = 0;
  for (int j = 0; j < n; j++) {
    if (gap)
      usleep(gap);
    char out[PAYLOAD];
    unsigned char *p = req + j * w;
    uint64_t t = now();
    int k = probe(p, w, out);
    if (k)
      hits++;
    else
      k = one((char *)p, w, out);
    ns[j] = now() - t;
    if (k != z || memcmp(out, resp + j * z, z))
      return -j - 1;
  }
  return hits;
}
// Readers race one writer. Check each accepted reply contains one complete
// repeated-byte value. The writer checks its precise version after every ack.
int race(const unsigned char *p, int n, int iters) {
  int hits = 0;
  for (int i = 0; i < iters; i++) {
    char out[PAYLOAD];
    int len = probe(p, n, out);
    if (!len)
      continue;
    if (len != 39 || memcmp(out, "$32\r\n", 5) || memcmp(out + 37, "\r\n", 2))
      return -1;
    for (int j = 6; j < 37; j++)
      if (out[j] != out[5])
        return -2;
    hits++;
  }
  return hits;
}

// TCP acknowledgement is authoritative. A bounded nonblocking receive is
// tested only while a command is in flight, never while the client is idle.
int write_read(int fd, int n, const char *sets, int sw, const char *gets,
               int gw, const char *expected, int ew, int gap, int wait_ns,
               uint64_t *times) {
  int hits = 0;
  for (int i = 0; i < n; i++) {
    if (gap > 0)
      usleep(gap);
    char ack[5], out[PAYLOAD];
    uint64_t t = now();
    if (send(fd, sets + i * sw, sw, 0) != sw)
      return -1;
    int got = 0;
    if (wait_ns) {
      uint64_t until = now() + wait_ns;
      do {
        int r = recv(fd, ack, 5, MSG_DONTWAIT);
        if (r > 0) {
          got = r;
          break;
        }
        if (!r || (errno != EAGAIN && errno != EINTR))
          return -2;
      } while (now() < until);
    }
    if (got < 5 && recv(fd, ack + got, 5 - got, MSG_WAITALL) != 5 - got)
      return -3;
    if (memcmp(ack, "+OK\r\n", 5))
      return -4;
    uint64_t w = now();
    if (gap < 0)
      usleep(-gap);
    uint64_t read_start = gap < 0 ? now() : w;
    const char *req = gets + i * gw;
    int k = probe((const unsigned char *)req, gw, out);
    if (k)
      hits++;
    else
      k = one(req, gw, out);
    uint64_t end = now();
    if (k != ew || memcmp(out, expected + i * ew, ew))
      return -5;
    times[2 * i] = w - t;
    times[2 * i + 1] = end - read_start;
  }
  return hits;
}

// One event loop, up to 64 ready plain SETs. Abort the run on any short
// write or unexpected reply. Retrying could duplicate a committed write.
enum dispatch { SERIAL, SOCKETS, PIPELINE, GATHER, PACKED };

static int read_oks(int fd, int count, uint64_t start, uint64_t *times) {
  char buf[64 * 5];
  int have = 0, done = 0;
  while (done < count) {
    ssize_t n = recv(fd, buf + have, count * 5 - have, 0);
    if (n <= 0)
      return -1;
    have += n;
    while ((done + 1) * 5 <= have) {
      if (memcmp(buf + done * 5, "+OK\r\n", 5))
        return -1;
      times[done++] = now() - start;
    }
  }
  return 0;
}

int tcp_sets(const int *fds, int count, int rounds, int strategy,
             const char *data, int width, uint64_t *times) {
  if (count < 1 || count > 64 || width < 1 || width > 120 ||
      strategy < SERIAL || strategy > PACKED)
    return -1;
  for (int r = 0; r < rounds; r++, data += count * width, times += count) {
    struct pollfd pending[64];
    struct iovec frames[64];
    uint64_t start = now();
    if (strategy == GATHER) {
      for (int j = 0; j < count; j++)
        frames[j] = (struct iovec){(void *)(data + j * width), (size_t)width};
      if (writev(fds[0], frames, count) != count * width)
        return -1;
    } else if (strategy == PACKED) {
      if (send(fds[0], data, count * width, 0) != count * width)
        return -1;
    } else {
      for (int j = 0; j < count; j++) {
        int fd = fds[strategy == SOCKETS ? j : 0];
        if (send(fd, data + j * width, width, 0) != width)
          return -1;
        if (strategy == SERIAL && read_oks(fd, 1, start, times + j))
          return -1;
        if (strategy == SOCKETS)
          pending[j] = (struct pollfd){fd, POLLIN, 0};
      }
    }
    if (strategy == SOCKETS) {
      for (int left = count; left;) {
        if (poll(pending, count, 2000) <= 0)
          return -1;
        for (int j = 0; j < count; j++) {
          if (!pending[j].revents)
            continue;
          if (read_oks(fds[j], 1, start, times + j))
            return -1;
          pending[j].fd = -1;
          left--;
        }
      }
    } else if (strategy != SERIAL && read_oks(fds[0], count, start, times)) {
      return -1;
    }
  }
  return 0;
}

// Time each operation separately, including any queue fallback.
int set_trial(int direct, int count, int gap, const unsigned char *sets, int sw,
              const unsigned char *gets, int gw, const char *want, int rw,
              uint64_t *times) {
  char reply[PAYLOAD];
  int hits = 0;
  for (int i = 0; i < count; i++, sets += sw, gets += gw, want += rw) {
    if (gap)
      usleep(gap);
    uint64_t start = now();
    int hit = direct && direct_set(sets, sw);
    if (!hit && (one((const char *)sets, sw, reply) != 5 ||
                 memcmp(reply, "+OK\r\n", 5)))
      return -1;
    uint64_t done = now();
    if (!gw) {
      hits += hit;
      times[i * 2] = done - start;
      times[i * 2 + 1] = 0;
      continue;
    }
    int n = probe(gets, gw, reply);
    if (!n)
      n = one((const char *)gets, gw, reply);
    uint64_t end = now();
    if (n != rw || memcmp(reply, want, rw))
      return -2;
    hits += hit;
    times[i * 2] = done - start;
    times[i * 2 + 1] = end - done;
  }
  return hits;
}

int backed_off(void) { return interruptions == 2; }

int grant_open(void) {
  uint64_t t = journal ? atomic_load(&journal->token) : 0;
  return t &&
         (banks ? t != FROZEN && t - atomic_load(&banks->head) < 2 * LOG_CAP
                : (t & 255) < LOG_CAP) &&
         live();
}

#ifdef HAS_CELLS
// Untimed encoding, one timer per native loop. mode 0 GET, 1 SET, 2 pair.
// Include queue fallback on any unavailable grant or missing read image.
int handle_trial(int mode, unsigned n, const uint64_t *ids,
                 const uint64_t *values, const unsigned char *sets, int sw,
                 const unsigned char *gets, int gw, uint64_t *elapsed) {
  int falls = 0;
  char out[PAYLOAD];
  uint64_t start = now();
  for (unsigned i = 0; i < n; i++) {
    const unsigned char *set = sets + i * sw, *get = gets + i * gw;
    if (mode != 0) {
      if (!(ids ? set8(ids[i], values[i]) : direct_set(set, sw))) {
        if (one((const char *)set, sw, out) != 5 || memcmp(out, "+OK\r\n", 5))
          return -1;
        falls++;
      }
    }
    if (mode != 1) {
      uint64_t value;
      if (!ids || !get8(ids[i], &value)) {
        int len = ids ? 0 : probe(get, gw, out);
        if (!len) {
          len = one((const char *)get, gw, out);
          falls++;
        }
        if (len != 14 || memcmp(out, "$8\r\n", 4) ||
            memcmp(out + 12, "\r\n", 2))
          return -2;
        memcpy(&value, out + 4, 8);
      }
      if (value != values[i])
        return -3;
    }
  }
  *elapsed = now() - start;
  return falls;
}
#endif

#ifdef HAS_CELLS
// On a miss (-1), discard the output. Zero is a valid empty string.
// The cell snapshot linearizes the read. Reuse after the snapshot is
// detected even if the writer is already publishing a different key.
int registered_bytes(uint64_t id, unsigned char *dst, unsigned cap) {
  uint64_t index = id - base_id;
  if (!pool || index >= registry->count || !live())
    return -1;
  Cell image = snapshot(&registry->cells[index]);
  for (;;) {
    uint64_t ref = image >> 64;
    if (image & PRESENT) {
      if (cap < 8)
        return -1;
      memcpy(dst, &ref, 8);
      return 8;
    }
    if (!(image & EXTERNAL))
      return -1;
    unsigned len = ref & FIELD_MASK, offset = (ref >> FIELD_BITS) & FIELD_MASK;
    if (len > cap || len > MAX_BYTES)
      return -1;
    const _Atomic Cell *src;
    if (image & CHANGED) {
      if (!writer || offset >= STAGE_BLOCKS ||
          offset * 64 + len > sizeof writer->stage)
        return -1;
      src = writer->stage + offset * 4;
    } else {
      if (offset + (len + 15) / 16 > POOL_WORDS)
        return -1;
      src = pool->words + offset;
    }
    unsigned i = 0;
    // Both writers zero-fill the last word. Copy that padding only when
    // the caller has room. Never touch another record, even on wrap.
    unsigned rounded = (len + 15) & ~15u;
    unsigned full = rounded <= cap ? rounded : len & ~15u;
    for (; i < full; i += 16) {
      Cell v = atomic_load_explicit(src + i / 16, memory_order_relaxed);
      memcpy(dst + i, &v, 16);
    }
    if (i < len) {
      Cell v = atomic_load_explicit(src + i / 16, memory_order_relaxed);
      memcpy(dst + i, &v, len - i);
    }
    atomic_thread_fence(memory_order_acquire);
    Cell after = snapshot(&registry->cells[index]);
    if (((after ^ image) & (EXTERNAL | CHANGED)) ||
        (uint64_t)(after >> 64) != ref) {
      // An idle drain can move an unchanged value during the copy.
      // Start over from the validated server reference. This happens at
      // most once: the new image has CHANGED clear and is rechecked too.
      if ((image & CHANGED) && (after & (EXTERNAL | CHANGED)) == EXTERNAL &&
          live()) {
        image = after;
        continue;
      }
      return -1;
    }
    return len;
  }
}
// Copy to independent destinations, then verify every byte outside the timer.
int bytes_trial(unsigned n, const uint64_t *ids, const unsigned *sizes,
                const unsigned char *expected, unsigned stride,
                uint64_t *elapsed) {
  unsigned char *buf = malloc(128 * stride);
  if (!buf)
    return -1;
  int lens[128], rc = 0;
  *elapsed = 0;
  for (unsigned base = 0; base < n; base += 128) {
    unsigned width = n - base < 128 ? n - base : 128;
    uint64_t start = now();
    for (unsigned j = 0; j < width; j++)
      lens[j] = registered_bytes(ids[base + j], buf + j * stride, stride);
    *elapsed += now() - start;
    for (unsigned j = 0; j < width; j++) {
      unsigned ix = ids[base + j] - base_id;
      if (lens[j] < 0) {
        rc = -2;
        goto done;
      }
      if ((unsigned)lens[j] != sizes[ix] ||
          memcmp(buf + j * stride, expected + ix * stride, lens[j])) {
        rc = -3;
        goto done;
      }
    }
  }
done:
  free(buf);
  return rc;
}

// A steady-state control with all 256 names. On a miss, read and verify
// the entire reply on a persistent TCP connection, repopulating the pool.
int pool_pressure(int fd, unsigned n, const uint64_t *ids, const char *gets,
                  int width, const char *bulk, int reply_size, int value_size,
                  uint64_t *elapsed) {
  unsigned char out[MAX_BYTES + 16];
  int misses = 0;
  if (value_size < 0 || value_size > MAX_BYTES || reply_size > sizeof out ||
      reply_size < value_size + 6)
    return -1;
  uint64_t start = now();
  for (unsigned i = 0; i < n; i++) {
    unsigned ix = ids[i] - base_id;
    const char *expected = bulk + ix * reply_size;
    int len = registered_bytes(ids[i], out, MAX_BYTES);
    if (len < 0) {
      misses++;
      if (send(fd, gets + ix * width, width, 0) != width ||
          recv(fd, out, reply_size, MSG_WAITALL) != reply_size ||
          memcmp(out, expected, reply_size))
        return -2;
    } else if (len != value_size ||
               memcmp(out, expected + reply_size - value_size - 2, len))
      return -3;
  }
  *elapsed = now() - start;
  return misses;
}

// A TCP turn revokes a grant. On refusal only, ask the parked owner to
// drain and open a new grant. Never retry an acknowledged write.
int renew_bytes(uint64_t id) {
  unsigned long i = id - base_id;
  if (!writer || i >= registry->count || !live())
    return 0;
  uint64_t old = (uint64_t)atomic_load(&registry->cells[i]) & ~UINT64_C(15);
  if (atomic_exchange(&q->parked, 0)) {
    ring();
    wakes++;
  }
  uint64_t end = now() + 200000;
  do {
    // Wait for the last slot. Using the first published slot could cause
    // a second wake when a subsequent key has not yet received its grant.
    uint64_t state =
        (uint64_t)atomic_load(&registry->cells[registry->count - 1]);
    if ((state & OWNED) && (state & ~UINT64_C(15)) != old)
      return live();
  } while (now() < end);
  return 0;
}

// Both methods start with the same pre-encoded commands. The native
// caller already knows the value bounds and holds a registered handle.
typedef struct {
  uint64_t id;
  unsigned end, len;
} BinaryOp;
int binary_trial(int fd, int direct, unsigned count, const BinaryOp *ops,
                 const unsigned char *frames, uint64_t *times,
                 unsigned *retries, unsigned *misses) {
  unsigned pos = 0;
  unsigned char buf[MAX_BYTES];
  int falls = 0;
  for (unsigned j = 0; j < count; j++) {
    uint64_t id = ops[j].id;
    unsigned len = ops[j].len, end = ops[j].end;
    if (len > MAX_BYTES || end <= pos || len + 2 > end - pos)
      return -1;
    const unsigned char *v = frames + end - 2 - len;
    uint64_t t = now();
    int done = direct && registered_set_bytes(id, v, len);
    if (direct && !done) {
      (*retries)++;
      done = renew_bytes(id) && registered_set_bytes(id, v, len);
    }
    if (!done) {
      char ack[5];
      if (send(fd, frames + pos, end - pos, 0) != end - pos ||
          recv(fd, ack, sizeof ack, MSG_WAITALL) != sizeof ack ||
          memcmp(ack, "+OK\r\n", 5))
        return -2;
      falls++;
    }
    times[j] = now() - t;
    int got = registered_bytes(id, buf, sizeof buf);
    if (got < 0) {
      // A TCP SET can exceed the server mirror's available space.
      // Verify the authoritative reply even when no local image fits.
      if (done)
        return -5;
      if (id - base_id >= registry->count)
        return -3;
      (*misses)++;
      Name *name = &registry->names[id - base_id];
      char req[64], hdr[16], reply[MAX_BYTES + 16];
      int width = snprintf(req, sizeof req, "*2\r\n$3\r\nGET\r\n$%u\r\n",
                           (unsigned)name->len);
      memcpy(req + width, name->bytes, name->len);
      width += name->len;
      memcpy(req + width, "\r\n", 2);
      width += 2;
      int h = snprintf(hdr, sizeof hdr, "$%u\r\n", len);
      int need = h + len + 2;
      if (send(fd, req, width, 0) != width ||
          recv(fd, reply, need, MSG_WAITALL) != need || memcmp(reply, hdr, h) ||
          memcmp(reply + h, v, len) || memcmp(reply + h + len, "\r\n", 2))
        return -4;
    } else if (got != (int)len || memcmp(buf, v, len))
      return -3;
    pos = end;
  }
  return falls;
}
#endif

#ifdef HAS_CELLS
// The probe has its own receiver so it never delays the workload sockets.
uint64_t busy_observe(int fd, const char *size, unsigned n) {
  char buf[64];
  if (n > sizeof buf || recv(fd, buf, n, MSG_WAITALL) != n ||
      memcmp(buf, size, n))
    return 0;
  return now();
}

// Independent client threads. Fill each socket once, then replace each
// verified reply with another request until the trace runs out.
static _Atomic unsigned waiting;
void busy_reset(void) { atomic_store(&waiting, 0); }
int busy_trial(unsigned threads, int *fds, unsigned width, const char *cmd,
               unsigned len, const char *want, unsigned need, uint64_t *lat,
               int *remaining, const char *barrier, unsigned end, int probe) {
  uint64_t sent[64];
  char buf[64];
  if (!width || width > 64 || need > sizeof buf)
    return -1;
  uint64_t until = now() + 200000000;
  atomic_fetch_add(&waiting, 1);
  while (atomic_load(&waiting) < threads)
    if (now() > until)
      return -2;
  lat[128] = now();
  for (unsigned j = 0; j < 128 + width; j++) {
    unsigned i = j % width;
    if (j >= width) {
      unsigned k = j - width;
      if (recv(fds[i], buf, need, MSG_WAITALL) != need ||
          memcmp(buf, want, need))
        return -3;
      lat[k] = now() - sent[i];
      if (remaining && (k == 0 || k == 3 || k == 7 || k == 15))
        *remaining++ = staged_count();
      if (remaining && k == 15) {
        lat[130] = now();
        if (send(probe, barrier, end, 0) != end)
          return -5;
      }
    }
    if (j < 128) {
      sent[i] = now();
      if (send(fds[i], cmd, len, 0) != len)
        return -4;
    }
  }
  lat[129] = now();
  return 0;
}
#endif

#ifdef HAS_CELLS
// Each lane carries consecutive commands from one independent session.
// All 32 initial commands are ready at the gate. A validated reply makes
// its replacement ready. Charge dispatch and queueing to the new request.
typedef struct {
  unsigned end, reply;
} Boundary;

int window_trial(unsigned threads, const int *fds, unsigned depth,
                 unsigned count, const Boundary *ops, const char *commands,
                 const char *expected, uint64_t *times) {
  if (!depth || 32 % depth || count < 32 || count % 32)
    return -1;
  char buf[32 * 64];
  uint64_t ready[32];
  uint64_t until = now() + 200000000;
  atomic_fetch_add(&waiting, 1);
  while (atomic_load(&waiting) < threads)
    if (now() > until)
      return -2;
  uint64_t start = now();
  times[count] = start;
  for (unsigned i = 0; i < 32; i++)
    ready[i] = start;
  for (unsigned j = 0; j < count + 32; j += depth) {
    unsigned slot = j % 32;
    int fd = fds[slot / depth];
    if (j >= 32) {
      unsigned first = j - 32;
      unsigned base = first ? ops[first - 1].reply : 0;
      unsigned bytes = ops[first + depth - 1].reply - base;
      if (bytes > sizeof buf)
        return -3;
      unsigned have = 0, done = first;
      while (have < bytes) {
        ssize_t n = recv(fd, buf + have, bytes - have, 0);
        if (n <= 0 || memcmp(buf + have, expected + base + have, n))
          return -4;
        have += n;
        uint64_t t = now();
        while (done < first + depth && ops[done].reply <= base + have) {
          times[done] = t - ready[done % 32];
          ready[done % 32] = t;
          done++;
        }
      }
    }
    if (j < count) {
      unsigned offset = j ? ops[j - 1].end : 0;
      unsigned len = ops[j + depth - 1].end - offset;
      // Short sends abort the trial. Never replay an ambiguous SET.
      if (send(fd, commands + offset, len, 0) != len)
        return -5;
    }
  }
  times[count + 1] = now();
  return 0;
}

// Snapshot the server from the driver, outside the request loop.
int server_activity(int pid, uint32_t *out) {
  struct proc_taskinfo info;
  if (proc_pidinfo(pid, PROC_PIDTASKINFO, 0, &info, sizeof info) != sizeof info)
    return -1;
  out[0] = info.pti_syscalls_unix;
  out[1] = info.pti_syscalls_mach;
  out[2] = info.pti_csw;
  return 0;
}

uint64_t independent_now(void) { return now(); }

// One blocking caller per socket. Zero period means closed loop.
// Fixed deadlines charge timer overshoot and previous requests' backlog.
int independent_trial(int fd, unsigned count, const Boundary *ops,
                      const char *commands, const char *expected, uint64_t due,
                      uint64_t period, int precise, uint64_t *times) {
  int timer = precise ? kqueue() : -1;
  if (precise && timer < 0)
    return -4;
  int rc = 0;
  mach_timebase_info_data_t tb;
  mach_timebase_info(&tb);
  char buf[64];
  unsigned offset = 0, base = 0;
  for (unsigned i = 0; i < count; i++) {
    if (now() < due) {
      uint64_t ticks = ((__uint128_t)due * tb.denom + tb.numer - 1) / tb.numer;
      if (!precise) {
        if (mach_wait_until(ticks) != KERN_SUCCESS || now() < due)
          return -1;
      } else {
        struct kevent change, event;
        EV_SET(&change, 1, EVFILT_TIMER, EV_ADD | EV_ONESHOT,
               NOTE_CRITICAL | NOTE_ABSOLUTE | NOTE_MACHTIME, ticks, NULL);
        if (kevent(timer, &change, 1, &event, 1, NULL) != 1 ||
            (event.flags & EV_ERROR) || now() < due) {
          rc = -1;
          break;
        }
      }
    }
    times[count + i] = now() - due;
    unsigned len = ops[i].end - offset;
    unsigned bytes = ops[i].reply - base;
    if (bytes > sizeof buf || send(fd, commands + offset, len, 0) != len) {
      rc = -2;
      break;
    }
    if (recv(fd, buf, bytes, MSG_WAITALL) != bytes ||
        memcmp(buf, expected + base, bytes)) {
      rc = -3;
      break;
    }
    uint64_t done = now();
    times[i] = done - due;
    due = period ? due + period : done;
    offset += len;
    base += bytes;
    times[2 * count] = done;
  }
  if (precise)
    close(timer);
  return rc;
}
#endif
