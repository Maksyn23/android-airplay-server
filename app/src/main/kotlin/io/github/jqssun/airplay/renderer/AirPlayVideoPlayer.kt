package io.github.jqssun.airplay.renderer

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.Surface
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.common.VideoSize
import androidx.media3.common.util.UnstableApi
import androidx.media3.common.util.Util
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.HttpDataSource
import androidx.media3.exoplayer.DecoderReuseEvaluation
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.analytics.AnalyticsListener
import androidx.media3.exoplayer.hls.HlsMediaSource
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import java.util.concurrent.atomic.AtomicInteger

// rate is 0 while buffering; speed is the configured rate regardless of pause state
// native reads the effective rate, overlay reads playWhenReady + speed + skipSilence
data class PlaybackSnapshot(
    val position: Float,
    val duration: Float,
    val rate: Float,
    val ready: Boolean,
    val playWhenReady: Boolean,
    val speed: Float = 1f,
    val skipSilence: Boolean = false,
    val buffering: Boolean = false,
)

// exoplayer calls stay on the main thread; native only reads the onPlaybackInfo snapshot
class AirPlayVideoPlayer(private val context: Context) {

    private val mainHandler = Handler(Looper.getMainLooper())
    private var player: ExoPlayer? = null
    private var pendingSurface: Surface? = null
    private var clientGain = 1f

    var onPlaybackInfo: ((PlaybackSnapshot) -> Unit)? = null
    var onVideoSize: ((width: Int, height: Int, aspect: Float) -> Unit)? = null
    var onTitle: ((String?) -> Unit)? = null
    var onEnded: (() -> Unit)? = null
    var onError: ((String) -> Unit)? = null

    // bumped by the caller of play(): a late end of the previous video must not stop the new one
    private val generation = AtomicInteger()

    private var recoveries = 0
    private var recovering = false
    private val _recover = Runnable {
        recovering = false
        // resumes from the position of the failure
        player?.prepare()
    }

    private val _reportTick = object : Runnable {
        override fun run() {
            _reportPlaybackInfo()
            mainHandler.postDelayed(this, REPORT_INTERVAL_MS)
        }
    }

    @androidx.annotation.OptIn(UnstableApi::class)
    private val _stats = object : AnalyticsListener {
        override fun onDroppedVideoFrames(eventTime: AnalyticsListener.EventTime, droppedFrames: Int, elapsedMs: Long) {
            Log.i(TAG, "dropped $droppedFrames frames in ${elapsedMs}ms")
        }
        override fun onVideoInputFormatChanged(
            eventTime: AnalyticsListener.EventTime, format: Format, evaluation: DecoderReuseEvaluation?,
        ) {
            Log.i(TAG, "video ${format.width}x${format.height}@${format.frameRate} ${format.codecs} ${format.bitrate / 1000} kbit/s")
        }
    }

    private var _listener: Player.Listener? = null

    @androidx.annotation.OptIn(UnstableApi::class)
    private fun _listener(gen: Int) = object : Player.Listener {
        private fun ended() {
            if (gen == generation.get()) onEnded?.invoke()
        }
        override fun onPlayerError(error: PlaybackException) {
            Log.w(TAG, "playback error", error)
            if (_isTransient(error) && recoveries < MAX_RECOVERIES) {
                if (error.errorCode == PlaybackException.ERROR_CODE_BEHIND_LIVE_WINDOW) player?.seekToDefaultPosition()
                recoveries++
                recovering = true
                onError?.invoke("${error.errorCodeName}, retry $recoveries/$MAX_RECOVERIES")
                mainHandler.postDelayed(_recover, RECOVERY_DELAY_MS)
                return
            }
            onError?.invoke(error.errorCodeName)
            ended()
        }
        override fun onPlaybackStateChanged(state: Int) {
            if (state == Player.STATE_READY) recoveries = 0
            if (state == Player.STATE_ENDED) ended()
        }
        override fun onTimelineChanged(timeline: Timeline, reason: Int) {
            // duration is usually established here (esp. hls): report so the held /play releases
            _reportPlaybackInfo()
        }
        override fun onMediaMetadataChanged(mediaMetadata: MediaMetadata) {
            onTitle?.invoke(mediaMetadata.title?.toString())
        }
        override fun onVideoSizeChanged(videoSize: VideoSize) {
            if (videoSize.height == 0) return
            val width = (videoSize.width * videoSize.pixelWidthHeightRatio).toInt()
            onVideoSize?.invoke(width, videoSize.height, width.toFloat() / videoSize.height)
        }
    }

    @androidx.annotation.OptIn(UnstableApi::class)
    fun play(location: String, startPositionSeconds: Float) {
        val gen = generation.incrementAndGet()
        mainHandler.post { _play(location, startPositionSeconds, gen) }
    }

    @androidx.annotation.OptIn(UnstableApi::class)
    private fun _play(location: String, startPositionSeconds: Float, gen: Int) {
        // recycling must not report the stopped sentinel: senders poll right after /play
        _stopInternal(reportStopped = false)
        val retries = DefaultLoadErrorHandlingPolicy(LOAD_RETRIES)
        val sources = DefaultMediaSourceFactory(context).setLoadErrorHandlingPolicy(retries)
        val p = ExoPlayer.Builder(context, sources).build().also {
            it.addAnalyticsListener(_stats)
            _listener = _listener(gen).also(it::addListener)
            pendingSurface?.let { s -> it.setVideoSurface(s) }
            it.volume = clientGain
        }
        player = p
        val item = MediaItem.fromUri(location)
        val startMs = (startPositionSeconds * 1000).toLong()
        if (Util.inferContentType(item.localConfiguration!!.uri) == C.CONTENT_TYPE_HLS) {
            val hls = HlsMediaSource.Factory(DefaultDataSource.Factory(context))
                .setPlaylistParserFactory(OriginalAudioHlsParserFactory())
                .setLoadErrorHandlingPolicy(retries)
            p.setMediaSource(hls.createMediaSource(item), startMs)
        } else {
            p.setMediaItem(item, startMs)
        }
        p.playWhenReady = true
        p.prepare()
        onPlaybackInfo?.invoke(PlaybackSnapshot(startPositionSeconds, 0f, 0f, false, true))
        mainHandler.postDelayed(_reportTick, REPORT_INTERVAL_MS)
    }

    fun scrub(positionSeconds: Float) = mainHandler.post {
        player?.seekTo((positionSeconds * 1000).toLong())
    }

    // coalesces the seek spam from drag-seeking
    @androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
    fun setScrubbing(enabled: Boolean) = mainHandler.post {
        player?.isScrubbingModeEnabled = enabled
    }

    fun setRate(rate: Float) = mainHandler.post {
        val p = player ?: return@post
        if (rate <= 0f) {
            p.playWhenReady = false
        } else {
            p.playbackParameters = PlaybackParameters(rate.coerceAtLeast(0.1f))
            p.playWhenReady = true
        }
    }

    // local-only: the sender self-syncs from its next /playback-info poll
    fun setPlaying(playing: Boolean) = mainHandler.post {
        player?.playWhenReady = playing
    }

    // local speed toggle: unlike setRate it must not resume a paused player
    fun setSpeed(speed: Float) = mainHandler.post {
        player?.playbackParameters = PlaybackParameters(speed.coerceAtLeast(0.1f))
    }

    // linear, unity unless sender volume isn't synced to receiver
    fun setClientGain(gain: Float) = mainHandler.post {
        clientGain = gain
        player?.volume = gain
    }

    fun setSkipSilence(enabled: Boolean) = mainHandler.post {
        player?.skipSilenceEnabled = enabled
    }

    fun seekBy(deltaMs: Long) = mainHandler.post {
        val p = player ?: return@post
        var target = (p.currentPosition + deltaMs).coerceAtLeast(0)
        val duration = p.duration
        if (duration != C.TIME_UNSET) {
            target = target.coerceAtMost(duration)
        }
        p.seekTo(target)
    }

    fun setSurface(surface: Surface) = mainHandler.post {
        pendingSurface = surface
        player?.setVideoSurface(surface)
    }

    // no-op if a newer surface already replaced this one
    fun clearSurface(surface: Surface) = mainHandler.post {
        if (pendingSurface !== surface) return@post
        pendingSurface = null
        player?.setVideoSurface(null)
    }

    fun stop() = mainHandler.post { _stopInternal(reportStopped = true) }

    private fun _stopInternal(reportStopped: Boolean) {
        mainHandler.removeCallbacks(_reportTick)
        mainHandler.removeCallbacks(_recover)
        recoveries = 0
        recovering = false
        player?.let {
            _listener?.let(it::removeListener)
            it.release()
        }
        player = null
        // duration=-1 is the "video finished" sentinel for the playback-info handler
        if (reportStopped) {
            onPlaybackInfo?.invoke(PlaybackSnapshot(0f, -1f, 0f, false, false))
        }
    }

    @androidx.annotation.OptIn(UnstableApi::class)
    private fun _isTransient(error: PlaybackException) = when (error.errorCode) {
        PlaybackException.ERROR_CODE_BEHIND_LIVE_WINDOW,
        PlaybackException.ERROR_CODE_IO_UNSPECIFIED,
        PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED,
        PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT -> true
        PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS ->
            (error.cause as? HttpDataSource.InvalidResponseCodeException)?.responseCode
                .let { it == 408 || it == 429 || it in 500..599 }
        else -> false
    }

    private fun _reportPlaybackInfo() {
        val p = player ?: return
        val durationMs = p.duration
        val position = p.currentPosition / 1000f
        // 0 = live/unknown (TIME_UNSET); a real value only exists for vod
        val duration = if (durationMs == C.TIME_UNSET) 0f else durationMs / 1000f
        val rate = if (p.playWhenReady && p.playbackState == Player.STATE_READY) p.playbackParameters.speed else 0f
        // readyToPlay = the timeline is established, NOT exoplayer's buffering state: for vod that means the duration is known; for live there is no duration so being playable is enough. the sender holds its timeline (and /play) until this, so it must not go true early
        val ready = if (p.isCurrentMediaItemLive) p.playbackState == Player.STATE_READY
                    else durationMs != C.TIME_UNSET
        onPlaybackInfo?.invoke(
            PlaybackSnapshot(
                position = position,
                duration = duration,
                rate = rate,
                ready = ready,
                playWhenReady = p.playWhenReady,
                speed = p.playbackParameters.speed,
                skipSilence = p.skipSilenceEnabled,
                buffering = recovering || p.playbackState == Player.STATE_BUFFERING,
            )
        )
    }

    companion object {
        private const val TAG = "AirPlayVideoPlayer"
        private const val REPORT_INTERVAL_MS = 250L
        // a short network outage must not end the video: each load is retried, then the player
        private const val LOAD_RETRIES = 6
        private const val MAX_RECOVERIES = 5
        private const val RECOVERY_DELAY_MS = 3_000L
    }
}
