#ifndef HLS_AUDIO_H
#define HLS_AUDIO_H

/*
 * reduces a youtube multivariant playlist to its original audio. other playlists are copied
 * unchanged. only if no original can be told apart, a language is chosen from langs
 * ("ru-RU:en-US"), then sender_choice (a rendition NAME), then DEFAULT=YES; both may be NULL.
 * returns a malloc'd string, NULL if out of memory
 */
char *hls_keep_original_audio(const char *playlist, const char *langs, const char *sender_choice);

/*
 * the youtube app hands over playlists one at a time, about 0.4 s each, and offers every quality
 * in h264 and vp9. keeps only h264 from 480p up and the audio it uses, so that playback starts
 * sooner; unchanged if that would cost quality. returns a malloc'd string, NULL if out of memory
 */
char *hls_keep_fast_variants(const char *playlist);

#endif
