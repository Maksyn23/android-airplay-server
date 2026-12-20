/*
 * youtube offers dubs in two layouts: EXT-X-MEDIA renditions (youtube app) or the same variant
 * repeated per language (direct googlevideo url). in both a dub can be DEFAULT or have the highest
 * bandwidth, so neither player defaults nor variant order can be trusted to pick the original
 */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#ifdef __ANDROID__
#include <android/log.h>
#define LOG(...) __android_log_print(ANDROID_LOG_INFO, "AirPlayNative", __VA_ARGS__)
#else
#define LOG(...) (fprintf(stderr, __VA_ARGS__), fputc('\n', stderr))
#endif

#include "hls_audio.h"

#define MEDIA_TAG "#EXT-X-MEDIA:"
#define VARIANT_TAG "#EXT-X-STREAM-INF:"

/* see _quality; the minimum is 480p */
#define MIN_QUALITY 440
#define FULL_QUALITY 1000

typedef enum { UNTAGGED, ORIGINAL, DUB } kind_t;

typedef struct {
    const char *ptr;
    size_t len;
} span_t;

typedef struct {
    span_t text;     /* including newline */
    bool media;      /* EXT-X-MEDIA audio rendition */
    bool variant;    /* EXT-X-STREAM-INF */
    bool is_default;
    bool drop;
    kind_t kind;
    span_t lang;
    span_t name;
    span_t id;
    span_t group;    /* GROUP-ID of a rendition, AUDIO of a variant */
} line_t;

static bool _starts(span_t s, const char *prefix) {
    size_t n = strlen(prefix);
    return s.len >= n && !memcmp(s.ptr, prefix, n);
}

static bool _equals(span_t s, const char *str) {
    return s.len == strlen(str) && !memcmp(s.ptr, str, s.len);
}

static bool _same(span_t a, span_t b) {
    return a.len == b.len && !memcmp(a.ptr, b.ptr, a.len);
}

static bool _ends(span_t s, const char *suffix) {
    size_t n = strlen(suffix);
    return s.len >= n && !memcmp(s.ptr + s.len - n, suffix, n);
}

static bool _contains(const char *hay, size_t len, const char *needle) {
    size_t n = strlen(needle);
    for (size_t i = 0; i + n <= len; i++) {
        if (!memcmp(hay + i, needle, n)) return true;
    }
    return false;
}

/* value of an attribute without quotes; commas inside quoted values are not separators */
static span_t _attr(span_t line, const char *key) {
    const char *end = line.ptr + line.len;
    const char *p = memchr(line.ptr, ':', line.len);
    size_t key_len = strlen(key);
    while (p && ++p < end) {
        const char *eq = memchr(p, '=', end - p);
        if (!eq) break;
        const char *val = eq + 1;
        const char *val_end;
        const char *next;
        if (val < end && *val == '"') {
            val++;
            val_end = memchr(val, '"', end - val);
            if (!val_end) break;
            next = memchr(val_end, ',', end - val_end);
        } else {
            next = memchr(val, ',', end - val);
            val_end = next ? next : end;
        }
        if ((size_t) (eq - p) == key_len && !memcmp(p, key, key_len)) {
            return (span_t) { val, val_end - val };
        }
        p = next;
    }
    return (span_t) { "", 0 };
}

static int _base64(char c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '-' || c == '+') return 62;
    if (c == '_' || c == '/') return 63;
    return -1;
}

/* xtags is a base64 protobuf of key/value strings, e.g. acont=dubbed-auto, lang=en-US */
static kind_t _kind(span_t xtags, span_t id, span_t name) {
    char buf[256];
    size_t len = 0;
    uint32_t acc = 0;
    int bits = 0;
    for (size_t i = 0; i < xtags.len && len < sizeof(buf); i++) {
        int v = _base64(xtags.ptr[i]);
        if (v < 0) break;
        acc = acc << 6 | (uint32_t) v;
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            buf[len++] = (char) (acc >> bits);
        }
    }
    if (_contains(buf, len, "acont")) {
        return _contains(buf, len, "original") ? ORIGINAL : DUB;
    }
    /* content id is <language>.<type> */
    if (_ends(id, ".4")) return ORIGINAL;
    if (_ends(id, ".3") || _ends(id, ".10")) return DUB;
    if (_ends(name, " - original")) return ORIGINAL;
    if (_contains(name.ptr, name.len, " - dubbed")) return DUB;
    return UNTAGGED;
}

static size_t _split(const char *playlist, line_t *lines) {
    size_t count = 0;
    for (const char *p = playlist; *p; count++) {
        const char *nl = strchr(p, '\n');
        size_t len = nl ? (size_t) (nl + 1 - p) : strlen(p);
        if (lines) {
            line_t *l = &lines[count];
            l->text = (span_t) { p, len };
            span_t body = l->text;
            while (body.len && (body.ptr[body.len - 1] == '\n' || body.ptr[body.len - 1] == '\r')) body.len--;
            l->variant = _starts(body, VARIANT_TAG);
            l->media = _starts(body, MEDIA_TAG) && _equals(_attr(body, "TYPE"), "AUDIO");
            if (l->variant || l->media) {
                l->id = _attr(body, "YT-EXT-AUDIO-CONTENT-ID");
                l->lang = _attr(body, "LANGUAGE");
                l->name = _attr(body, "NAME");
                l->group = _attr(body, l->media ? "GROUP-ID" : "AUDIO");
                l->is_default = _equals(_attr(body, "DEFAULT"), "YES");
                l->kind = _kind(_attr(body, "YT-EXT-XTAGS"), l->id, l->name);
            }
        }
        p += len;
    }
    return count;
}

static const line_t *_choose(const line_t *lines, size_t count, kind_t kind,
                             const char *langs, const char *sender_choice) {
    for (const char *lang = langs; lang && *lang; ) {
        size_t n = strcspn(lang, ":-_");
        for (size_t i = 0; n && i < count; i++) {
            const line_t *l = &lines[i];
            if (l->media && l->kind == kind && strcspn(l->lang.ptr, "-_\"") == n &&
                !strncasecmp(l->lang.ptr, lang, n)) return l;
        }
        lang = strchr(lang, ':');
        if (lang) lang++;
    }
    const line_t *first = NULL;
    const line_t *def = NULL;
    for (size_t i = 0; i < count; i++) {
        const line_t *l = &lines[i];
        if (!l->media || l->kind != kind) continue;
        if (sender_choice && _equals(l->name, sender_choice)) return l;
        if (!first) first = l;
        if (!def && l->is_default) def = l;
    }
    return def ? def : first;
}

static void _filter_media(line_t *lines, size_t count, const char *langs, const char *sender_choice) {
    const line_t *original = NULL;
    bool untagged = false;
    for (size_t i = 0; i < count; i++) {
        if (!lines[i].media) continue;
        if (lines[i].kind == ORIGINAL && !original) original = &lines[i];
        untagged |= lines[i].kind == UNTAGGED;
    }
    const line_t *keep = original ? original
        : _choose(lines, count, untagged ? UNTAGGED : DUB, langs, sender_choice);
    if (!keep) return;
    for (size_t i = 0; i < count; i++) {
        line_t *l = &lines[i];
        if (!l->media) continue;
        /* an untagged rendition in the original's language is a copy of it */
        bool kind_ok = l->kind == keep->kind || (original && l->kind == UNTAGGED);
        l->drop = !kind_ok || !_same(l->lang, keep->lang);
        LOG("hls audio: %s %.*s \"%.*s\"%s", l->drop ? "drop" : "KEEP", (int) l->lang.len, l->lang.ptr,
            (int) l->name.len, l->name.ptr, l->is_default ? " (default)" : "");
    }
}

/* a group that offered dubs only is empty now: a variant using it would be silent */
static bool _lost_audio(const line_t *variant, const line_t *lines, size_t count) {
    bool known = false;
    for (size_t i = 0; i < count; i++) {
        if (!lines[i].media || !_same(lines[i].group, variant->group)) continue;
        if (!lines[i].drop) return false;
        known = true;
    }
    return known;
}

static void _drop_variants(line_t *lines, size_t count, bool (*drop_variant)(const line_t *, const line_t *, size_t)) {
    size_t kept = 0;
    for (size_t i = 0; i < count; i++) {
        if (lines[i].variant && !lines[i].drop && !drop_variant(&lines[i], lines, count)) kept++;
    }
    if (!kept) return;
    bool drop = false;
    for (size_t i = 0; i < count; i++) {
        line_t *l = &lines[i];
        if (l->variant) drop = drop_variant(l, lines, count);
        if (!drop) continue;
        l->drop = true;
        /* the variant ends with its uri line */
        if (*l->text.ptr != '#' && *l->text.ptr != '\n' && *l->text.ptr != '\r') drop = false;
    }
}

static bool _is_dub(const line_t *variant, const line_t *lines, size_t count) {
    (void) lines;
    (void) count;
    return variant->kind == DUB;
}

static bool _is_not_original(const line_t *variant, const line_t *lines, size_t count) {
    (void) lines;
    (void) count;
    return variant->kind != ORIGINAL;
}

static void _filter_variants(line_t *lines, size_t count) {
    _drop_variants(lines, count, _lost_audio);
    int total[3] = {0};
    for (size_t i = 0; i < count; i++) {
        if (lines[i].variant && !lines[i].drop) total[lines[i].kind]++;
    }
    if (!total[DUB]) return;
    LOG("hls variants: %d original, %d untagged, %d dubbed", total[ORIGINAL], total[UNTAGGED], total[DUB]);
    /* untagged variants copy the original; not needed if it is complete on its own */
    bool complete = total[ORIGINAL] >= total[UNTAGGED] && total[ORIGINAL] > 0;
    _drop_variants(lines, count, complete ? _is_not_original : _is_dub);
}

static line_t *_parse(const char *playlist, size_t *count) {
    *count = _split(playlist, NULL);
    line_t *lines = calloc(*count + 1, sizeof(line_t));
    if (!lines) return NULL;
    for (size_t i = 0; i < *count; i++) {
        lines[i].lang.ptr = lines[i].name.ptr = lines[i].id.ptr = lines[i].group.ptr = "";
    }
    _split(playlist, lines);
    return lines;
}

/* frees lines */
static char *_join(const char *playlist, line_t *lines, size_t count) {
    char *out = malloc(strlen(playlist) + 1);
    char *pos = out;
    for (size_t i = 0; out && i < count; i++) {
        if (lines[i].drop) continue;
        memcpy(pos, lines[i].text.ptr, lines[i].text.len);
        pos += lines[i].text.len;
    }
    if (out) *pos = '\0';
    free(lines);
    return out;
}

static bool _is_youtube(const char *playlist) {
    return strstr(playlist, "YT-EXT-AUDIO-CONTENT-ID=") || strstr(playlist, "YT-EXT-XTAGS=");
}

char *hls_keep_original_audio(const char *playlist, const char *langs, const char *sender_choice) {
    if (!_is_youtube(playlist) && !strstr(playlist, " - dubbed")) return strdup(playlist);
    size_t count;
    line_t *lines = _parse(playlist, &count);
    if (!lines) return NULL;
    _filter_media(lines, count, langs, sender_choice);
    _filter_variants(lines, count);
    return _join(playlist, lines, count);
}

/* how much of a 1080p screen the fitted picture fills with real pixels, per mille; -1 if unknown */
static int _quality(const line_t *variant) {
    span_t res = _attr(variant->text, "RESOLUTION");
    int w = 0;
    int h = 0;
    char buf[24] = {0};
    if (!res.len || res.len >= sizeof(buf)) return -1;
    memcpy(buf, res.ptr, res.len);
    if (sscanf(buf, "%5dx%5d", &w, &h) != 2 || w <= 0 || h <= 0) return -1;
    int by_width = w * 1000 / 1920;
    int by_height = h * 1000 / 1080;
    int quality = by_width > by_height ? by_width : by_height;
    return quality < FULL_QUALITY ? quality : FULL_QUALITY;
}

static bool _is_h264(const line_t *variant) {
    span_t codecs = _attr(variant->text, "CODECS");
    for (size_t i = 0; i + 4 <= codecs.len; i++) {
        if (!strncasecmp(codecs.ptr + i, "avc1", 4) || !strncasecmp(codecs.ptr + i, "avc3", 4)) return true;
    }
    return false;
}

/* what the sender can be asked for: absolute and without a query */
static bool _is_fetchable(const line_t *lines, size_t count, size_t variant) {
    for (size_t i = variant + 1; i < count; i++) {
        span_t text = lines[i].text;
        if (*text.ptr == '#' || *text.ptr == '\n' || *text.ptr == '\r') continue;
        while (text.len && (text.ptr[text.len - 1] == '\n' || text.ptr[text.len - 1] == '\r')) text.len--;
        return _contains(text.ptr, text.len, "://") && _ends(text, ".m3u8");
    }
    return false;
}

static bool _is_slow(const line_t *variant, const line_t *lines, size_t count) {
    (void) lines;
    (void) count;
    return !_is_h264(variant) || _quality(variant) < MIN_QUALITY;
}

char *hls_keep_fast_variants(const char *playlist) {
    size_t count;
    line_t *lines = _parse(playlist, &count);
    if (!lines) return NULL;
    int best = 0;
    int best_h264 = 0;
    /* variables could name the audio groups */
    bool known = !strstr(playlist, "#EXT-X-DEFINE");
    for (size_t i = 0; i < count; i++) {
        if (!lines[i].variant) continue;
        int quality = _quality(&lines[i]);
        known &= quality >= 0 && _is_fetchable(lines, count, i);
        if (quality > best) best = quality;
        if (_is_h264(&lines[i]) && quality > best_h264) best_h264 = quality;
    }
    if (known && best_h264 >= MIN_QUALITY && best_h264 >= best) {
        _drop_variants(lines, count, _is_slow);
        for (size_t i = 0; i < count; i++) {
            if (!lines[i].media) continue;
            bool used = false;
            for (size_t j = 0; j < count && !used; j++) {
                used = lines[j].variant && !lines[j].drop && _same(lines[j].group, lines[i].group);
            }
            lines[i].drop = !used;
        }
    }
    int requests = 0;
    for (size_t i = 0; i < count; i++) requests += (lines[i].media || lines[i].variant) && !lines[i].drop;
    LOG("hls playlists to fetch: %d", requests);
    return _join(playlist, lines, count);
}
