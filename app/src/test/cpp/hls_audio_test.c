/*
 * host test, no device needed:
 * cc -fsanitize=address,undefined -Iapp/src/main/cpp app/src/test/cpp/hls_audio_test.c \
 *    app/src/main/cpp/hls_audio.c -o /tmp/hls_audio_test && /tmp/hls_audio_test
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "hls_audio.h"

#define ID(id, xtags) ",YT-EXT-XTAGS=\"" xtags "\",YT-EXT-AUDIO-CONTENT-ID=\"" id "\""
#define MEDIA(group, def, name, lang, tail) \
    "#EXT-X-MEDIA:URI=\"mlhls://localhost/" lang "/" group ".m3u8\",TYPE=AUDIO,GROUP-ID=\"" group \
    "\",DEFAULT=" def ",NAME=\"" name "\",LANGUAGE=\"" lang "\"" tail "\n"
#define VARIANT(uri, tail) "#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS=\"avc1.4D401F,mp4a.40.2\"" tail "\n" uri "\n"

/* acont=dubbed-auto, acont=original */
#define EN_DUB ID("en-US.10", "ChQKBWFjb250EgtkdWJiZWQtYXV0bwoNCgRsYW5nEgVlbi1VUw")
#define RU_ORIG ID("ru.4", "ChEKBWFjb250EghvcmlnaW5hbAoKCgRsYW5nEgJydQ")

#define EN(group) MEDIA(group, "YES", "English - dubbed-auto", "en-US", EN_DUB)
#define RU(group) MEDIA(group, "NO", "Russian - original", "ru", RU_ORIG)
#define VIDEO VARIANT("mlhls://localhost/v.m3u8", ",AUDIO=\"233\"")

static const struct {
    const char *name;
    const char *in;
    const char *out;
} cases[] = {
    { "renditions ordered by group",
      "#EXTM3U\n" EN("233") RU("233") EN("234") RU("234") VIDEO,
      "#EXTM3U\n" RU("233") RU("234") VIDEO },
    { "renditions ordered by language",
      "#EXTM3U\n" EN("233") EN("234") RU("233") RU("234") VIDEO,
      "#EXTM3U\n" RU("233") RU("234") VIDEO },
    { "original has no youtube tags",
      "#EXTM3U\n" EN("233") MEDIA("233", "NO", "Russian", "ru", "") VIDEO,
      "#EXTM3U\n" MEDIA("233", "NO", "Russian", "ru", "") VIDEO },
    { "original wins over a dub in the tv language",
      "#EXTM3U\n" MEDIA("233", "YES", "Russian - dubbed-auto", "ru", ID("ru.10", "")) MEDIA("233", "NO", "Japanese - original", "ja", ID("ja.4", "")) VIDEO,
      "#EXTM3U\n" MEDIA("233", "NO", "Japanese - original", "ja", ID("ja.4", "")) VIDEO },
    { "long language codes",
      "#EXTM3U\n" MEDIA("233", "YES", "Chinese - dubbed-auto", "zh-Hans", ID("zh-Hans.10", "")) RU("233") VIDEO,
      "#EXTM3U\n" RU("233") VIDEO },
    { "subtitles are kept",
      "#EXTM3U\n" EN("233") "#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID=\"s\",NAME=\"EN\",LANGUAGE=\"en\",URI=\"s\"\n" RU("233") VIDEO,
      "#EXTM3U\n" "#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID=\"s\",NAME=\"EN\",LANGUAGE=\"en\",URI=\"s\"\n" RU("233") VIDEO },
    { "only names tell the dub",
      "#EXTM3U\n" MEDIA("233", "YES", "English - dubbed-auto", "en", "") MEDIA("233", "NO", "Russian - original", "ru", "") VIDEO,
      "#EXTM3U\n" MEDIA("233", "NO", "Russian - original", "ru", "") VIDEO },
    { "no original at all: tv language",
      "#EXTM3U\n" EN("233") MEDIA("233", "NO", "Russian - dubbed-auto", "ru", ID("ru.10", "")) VIDEO,
      "#EXTM3U\n" MEDIA("233", "NO", "Russian - dubbed-auto", "ru", ID("ru.10", "")) VIDEO },
    { "one variant per language",
      "#EXTM3U\n" VARIANT("en", EN_DUB) VARIANT("ru", RU_ORIG) VARIANT("copy", ""),
      "#EXTM3U\n" VARIANT("ru", RU_ORIG) },
    { "variants: original has no tags",
      "#EXTM3U\n" VARIANT("en", EN_DUB) VARIANT("copy", ""),
      "#EXTM3U\n" VARIANT("copy", "") },
    { "variant of a dub-only group is dropped",
      "#EXTM3U\n" EN("233") RU("233") EN("234") VIDEO VARIANT("v2", ",AUDIO=\"234\""),
      "#EXTM3U\n" RU("233") VIDEO },
    { "both filters together keep a playable variant",
      "#EXTM3U\n" EN("233") RU("233") EN("234") VARIANT("silent", ",AUDIO=\"234\"") VARIANT("dub", EN_DUB),
      "#EXTM3U\n" RU("233") VARIANT("dub", EN_DUB) },
    { "not youtube: untouched",
      "#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"A\",LANGUAGE=\"en\",URI=\"a\"\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"B\",LANGUAGE=\"ru\",URI=\"b\"\n" VIDEO,
      "#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"A\",LANGUAGE=\"en\",URI=\"a\"\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"B\",LANGUAGE=\"ru\",URI=\"b\"\n" VIDEO },
    { "no trailing newline, crlf",
      "#EXTM3U\r\n#EXT-X-STREAM-INF:BANDWIDTH=2" EN_DUB "\r\nen\r\n#EXT-X-STREAM-INF:BANDWIDTH=1" RU_ORIG "\r\nru",
      "#EXTM3U\r\n#EXT-X-STREAM-INF:BANDWIDTH=1" RU_ORIG "\r\nru" },
    { "broken attributes", "#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,NAME=\"x,YT-EXT-XTAGS=\n#EXT-X-STREAM-INF:\n#EXT-X-MEDIA:", NULL },
    { "empty", "", "" },
};

#define RES(uri, res, codec, group) \
    "#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS=\"" codec ",mp4a.40.2\",RESOLUTION=" res ",AUDIO=\"" group "\"\n" uri "\n"

static const struct {
    const char *name;
    const char *in;
    const char *out;
} fast_cases[] = {
    { "h264 from 480p with its audio",
      "#EXTM3U\n" RU("233") RU("234") RES("x://a.m3u8", "1920x1080", "vp09.00.40.08", "234") RES("x://b.m3u8", "426x240", "avc1.4D4015", "233") RES("x://c.m3u8", "854x480", "avc1.4D401E", "234") RES("x://d.m3u8", "1920x1080", "avc1.640028", "234"),
      "#EXTM3U\n" RU("234") RES("x://c.m3u8", "854x480", "avc1.4D401E", "234") RES("x://d.m3u8", "1920x1080", "avc1.640028", "234") },
    { "1440p vp9 does not matter above 1080p h264",
      "#EXTM3U\n" RES("x://a.m3u8", "2560x1440", "vp09.00.50.08", "234") RES("x://d.m3u8", "1920x1080", "avc1.640028", "234"),
      "#EXTM3U\n" RES("x://d.m3u8", "1920x1080", "avc1.640028", "234") },
    { "portrait",
      "#EXTM3U\n" RES("x://a.m3u8", "1080x1920", "vp09.00.40.08", "234") RES("x://b.m3u8", "144x256", "avc1.4D400C", "234") RES("x://d.m3u8", "1080x1920", "avc1.640028", "234"),
      "#EXTM3U\n" RES("x://d.m3u8", "1080x1920", "avc1.640028", "234") },
    { "better quality only in vp9: untouched",
      "#EXTM3U\n" RU("233") RES("x://a.m3u8", "1920x1080", "vp09.00.40.08", "234") RES("x://c.m3u8", "854x480", "avc1.4D401E", "234"),
      "#EXTM3U\n" RU("233") RES("x://a.m3u8", "1920x1080", "vp09.00.40.08", "234") RES("x://c.m3u8", "854x480", "avc1.4D401E", "234") },
    { "low quality only: untouched",
      "#EXTM3U\n" RES("x://b.m3u8", "426x240", "avc1.4D4015", "233") RES("x://c.m3u8", "640x360", "avc1.4D401E", "234"),
      "#EXTM3U\n" RES("x://b.m3u8", "426x240", "avc1.4D4015", "233") RES("x://c.m3u8", "640x360", "avc1.4D401E", "234") },
    { "wide picture: h264 already fills the screen width",
      "#EXTM3U\n" RES("x://a.m3u8", "3840x1600", "vp09.00.50.08", "234") RES("x://d.m3u8", "1920x800", "avc1.640028", "234"),
      "#EXTM3U\n" RES("x://d.m3u8", "1920x800", "avc1.640028", "234") },
    { "avc3 is h264 too",
      "#EXTM3U\n" RES("x://a.m3u8", "1280x720", "vp09.00.31.08", "234") RES("x://b.m3u8", "1280x720", "AVC3.4D401F", "233") RES("x://d.m3u8", "1920x1080", "avc1.640028", "234"),
      "#EXTM3U\n" RES("x://b.m3u8", "1280x720", "AVC3.4D401F", "233") RES("x://d.m3u8", "1920x1080", "avc1.640028", "234") },
    { "one resolution unknown: untouched",
      "#EXTM3U\n" RES("x://c.m3u8", "854x480", "avc1.4D401E", "234") VIDEO,
      "#EXTM3U\n" RES("x://c.m3u8", "854x480", "avc1.4D401E", "234") VIDEO },
    { "relative uris: untouched",
      "#EXTM3U\n" RES("x://a.m3u8", "640x360", "avc1.4D401E", "234") RES("high.m3u8", "1280x720", "avc1.4D401F", "234"),
      "#EXTM3U\n" RES("x://a.m3u8", "640x360", "avc1.4D401E", "234") RES("high.m3u8", "1280x720", "avc1.4D401F", "234") },
    { "query: untouched",
      "#EXTM3U\n" RES("x://a.m3u8", "640x360", "avc1.4D401E", "234") RES("x://d.m3u8?token=1", "1920x1080", "avc1.640028", "234"),
      "#EXTM3U\n" RES("x://a.m3u8", "640x360", "avc1.4D401E", "234") RES("x://d.m3u8?token=1", "1920x1080", "avc1.640028", "234") },
    { "variables: untouched",
      "#EXTM3U\n#EXT-X-DEFINE:NAME=\"g\",VALUE=\"234\"\n" RU("234") RES("x://a.m3u8", "256x144", "avc1.4D400C", "{$g}") RES("x://d.m3u8", "1920x1080", "avc1.640028", "{$g}"),
      "#EXTM3U\n#EXT-X-DEFINE:NAME=\"g\",VALUE=\"234\"\n" RU("234") RES("x://a.m3u8", "256x144", "avc1.4D400C", "{$g}") RES("x://d.m3u8", "1920x1080", "avc1.640028", "{$g}") },
    { "no resolution: untouched", "#EXTM3U\n" VIDEO, "#EXTM3U\n" VIDEO },
    { "empty (fast)", "", "" },
};

static int check(const char *name, char *out, const char *expected) {
    int ok = out && (!expected || !strcmp(out, expected));
    printf("%s %s\n", ok ? "ok  " : "FAIL", name);
    if (!ok) printf("--- got\n%s\n", out ? out : "(null)");
    free(out);
    return !ok;
}

int main(void) {
    int failed = 0;
    for (size_t i = 0; i < sizeof(fast_cases) / sizeof(*fast_cases); i++) {
        failed += check(fast_cases[i].name, hls_keep_fast_variants(fast_cases[i].in), fast_cases[i].out);
    }
    for (size_t i = 0; i < sizeof(cases) / sizeof(*cases); i++) {
        failed += check(cases[i].name, hls_keep_original_audio(cases[i].in, "ru-RU:en-US", NULL), cases[i].out);
    }
    return failed ? 1 : 0;
}
