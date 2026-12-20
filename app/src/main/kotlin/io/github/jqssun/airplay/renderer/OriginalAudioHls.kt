package io.github.jqssun.airplay.renderer

import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.hls.playlist.DefaultHlsPlaylistParserFactory
import androidx.media3.exoplayer.hls.playlist.HlsMediaPlaylist
import androidx.media3.exoplayer.hls.playlist.HlsMultivariantPlaylist
import androidx.media3.exoplayer.hls.playlist.HlsPlaylist
import androidx.media3.exoplayer.hls.playlist.HlsPlaylistParserFactory
import androidx.media3.exoplayer.upstream.ParsingLoadable
import io.github.jqssun.airplay.bridge.NativeBridge
import java.io.InputStream

// youtube urls fetched by the player itself bypass the native playlist handling: drop dubs here too
@OptIn(UnstableApi::class)
internal class OriginalAudioHlsParserFactory : HlsPlaylistParserFactory {
    private val base = DefaultHlsPlaylistParserFactory()

    override fun createPlaylistParser(): ParsingLoadable.Parser<HlsPlaylist> {
        val parser = base.createPlaylistParser()
        return object : ParsingLoadable.Parser<HlsPlaylist> {
            override fun parse(uri: Uri, inputStream: InputStream): HlsPlaylist =
                parser.parse(uri, NativeBridge.nativeKeepOriginalAudio(inputStream.readBytes()).inputStream())
        }
    }

    override fun createPlaylistParser(
        multivariantPlaylist: HlsMultivariantPlaylist,
        previousMediaPlaylist: HlsMediaPlaylist?,
    ): ParsingLoadable.Parser<HlsPlaylist> = base.createPlaylistParser(multivariantPlaylist, previousMediaPlaylist)
}
