// Keep native long double precision for decimal increments. Blood passes
// opaque storage by address so neither ABI alignment nor padding is assumed.
#include <ctype.h>
#include <errno.h>
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

_Static_assert(sizeof(long double) <= 16 && LDBL_MAX_10_EXP + 22 < 5120,
               "unsupported long double");
static long double load_decimal(const void *p) {
    long double v;
    memcpy(&v, p, sizeof v);
    return v;
}
static void store_decimal(void *p, long double v) {
    memset(p, 0, 16);
    memcpy(p, &v, sizeof v);
}

int bc_decimal_parse(const unsigned char *s, size_t n, void *out) {
    char buf[5120], *end;
    if (!n || n >= sizeof buf || isspace(s[0])) return 0;
    memcpy(buf, s, n);
    buf[n] = 0;
    errno = 0;
    long double v = strtold(buf, &end);
    if (end != buf + n || isnan(v) || (errno == ERANGE && (!v || isinf(v)))) return 0;
    store_decimal(out, v);
    return 1;
}

void bc_decimal_limit(int sign, void *out) {
    store_decimal(out, sign < 0 ? -LDBL_MAX : LDBL_MAX);
}
int bc_decimal_finite(const void *p) { return !!isfinite(load_decimal(p)); }
int bc_decimal_less(const void *a, const void *b) { return load_decimal(a) < load_decimal(b); }
void bc_decimal_add(void *a, const void *b, int subtract) {
    long double y = load_decimal(b);
    store_decimal(a, load_decimal(a) + (subtract ? -y : y));
}
int bc_decimal_show(const void *p, char *out, size_t cap) {
    int n = snprintf(out, cap, "%.17Lf", load_decimal(p));
    if (n <= 0 || (size_t)n >= cap) return -1;
    while (n && out[n-1] == '0') --n;
    if (n && out[n-1] == '.') --n;
    if (n == 2 && out[0] == '-' && out[1] == '0') out[0] = '0', n = 1;
    return n;
}

// Negative results distinguish invalid range from a negative timeout.
// Check the exact power of two before converting to avoid signed overflow.
int64_t bc_decimal_millis(const void *p) {
    long double ms = load_decimal(p) * 1000;
    if (ms >= 0x1p63L) return -1;
    if (ms <= -1) return -2;
    int64_t whole = (int64_t)ms;
    if (whole == INT64_MAX && ms > whole) return -1;
    return whole + (ms > whole);
}

// Array aggregates use significant digits, including scientific notation.
int bc_decimal_general(const void *p, char *out, size_t cap) {
    long double v = load_decimal(p);
    return isnan(v) ? snprintf(out, cap, "nan") : snprintf(out, cap, "%.17Lg", v);
}
