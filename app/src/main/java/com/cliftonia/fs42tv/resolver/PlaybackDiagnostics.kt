package com.cliftonia.fs42tv.resolver

/**
 * What the resolver last handed the player, in words, for the settings screen.
 *
 * Exists because "the picture is not right" and "the picture is wrong in this specific way" are
 * hours apart in diagnosis, and nothing on screen said which rendition was playing. A whole
 * afternoon went into deciding whether a television was being given 4K VP9 - a question the
 * resolver knew the answer to the entire time and had no way to say.
 *
 * A single mutable field rather than a log: only the current answer matters, it is written once
 * per tune and read only when somebody opens settings.
 */
object PlaybackDiagnostics {

    @Volatile
    var lastStream: String = "NOTHING YET"
        private set

    /** How the last tune spent its time, and whether the prefetch had already done the work. */
    @Volatile
    var lastTiming: String = "NOTHING YET"
        private set

    private val prefetchHits = java.util.concurrent.atomic.AtomicInteger(0)
    private val prefetchMisses = java.util.concurrent.atomic.AtomicInteger(0)

    /**
     * Record where a tune's time went.
     *
     * Split deliberately. "Channel switching is slow" has two completely different causes with
     * two completely different fixes: resolving the url, which prefetching removes, and getting
     * the first frame out of the player, which it cannot touch. Without the split there is no way
     * to tell which one is being complained about.
     */
    fun recordTune(resolveMillis: Long, firstFrameMillis: Long, fromCache: Boolean) {
        if (fromCache) prefetchHits.incrementAndGet() else prefetchMisses.incrementAndGet()
        val hits = prefetchHits.get()
        val total = hits + prefetchMisses.get()
        lastTiming = "RESOLVE %dms + PLAY %dms, READY %d/%d".format(
            resolveMillis, firstFrameMillis - resolveMillis, hits, total)
    }

    /**
     * How mpv is pacing frames, and whether it knows the panel's refresh rate.
     *
     * Worth showing because the answer was wrong and silent for the whole life of this app.
     * `display-resample` resamples audio to the display's rate, so `display-fps-override=nothing`
     * beside it means the audio is being resampled against a guess - which is audio drifting
     * against the picture, and is invisible unless something says so.
     */
    @Volatile
    var lastSync: String = "NOT STARTED"
        private set

    /**
     * Which path resolved the last clip.
     *
     * Shown in settings because "is the accelerator actually being used" is otherwise
     * unanswerable from the sofa, and a server that has quietly stopped being reached looks
     * exactly like a server that was never worth having.
     */
    @Volatile
    var lastSource: String = "NOT STARTED"
        private set

    /**
     * What the decoders say they can sustain, which is not what they say they accept.
     *
     * Shown because "4K is janky and 1080p is smooth, on both engines" is answered by this line
     * and by nothing else on the screen.
     */
    @Volatile
    var decoders: String = "NOT ASKED"
        private set

    /**
     * What happened to captions on the last tune, in enough detail to end an argument.
     *
     * Written because "captions do not work" has now been diagnosed wrongly three times, each
     * time by reasoning about code rather than observing the device. There are four separate
     * places it can fail - the viewer's toggle, the resolve, the handover to the player, and the
     * player itself - and from the sofa they are indistinguishable. This names which.
     */
    @Volatile
    var captions: String = "NOT TRIED"
        private set

    /**
     * Whether the last extraction ON THE CALLING THREAD was refused by YouTube as a bot. Read by
     * the tune straight after its own resolve, so a refusal is not mistaken for a dead clip.
     *
     * Per thread because the neighbour prefetch and the guide music resolve through the same
     * resolver on threads of their own: with one shared flag, a background lookup starting at
     * the wrong moment cleared the tune's refusal and a good clip was condemned for six hours.
     */
    val refusedOnThisThread: Boolean get() = refusedHere.get() == true

    private val refusedHere = ThreadLocal<Boolean>()

    /** Whether the last extraction on the calling thread never reached YouTube - no network. */
    val offlineOnThisThread: Boolean get() = offlineHere.get() == true

    private val offlineHere = ThreadLocal<Boolean>()

    /** Why the last extraction on this device threw, or NONE when it did not. */
    @Volatile
    var lastFailure: String = "NONE"
        private set

    /** An extraction on this device: null as it starts, its failure if it then throws. */
    fun recordExtraction(failure: ResolveFailure?, offline: Boolean = false) {
        refusedHere.set(failure == ResolveFailure.BLOCKED)
        offlineHere.set(offline && failure != ResolveFailure.BLOCKED)
        lastFailure = when (failure) {
            null -> "NONE"
            ResolveFailure.BLOCKED -> "YOUTUBE REFUSED THIS TV"
            ResolveFailure.UNAVAILABLE -> "CLIP UNAVAILABLE"
            ResolveFailure.BROKEN -> "EXTRACTOR BROKEN"
        }
    }

    fun recordCaptions(state: String) {
        captions = state
    }

    fun recordDecoders(summary: String) {
        decoders = summary.uppercase()
    }

    fun recordSource(source: String) {
        lastSource = source.uppercase()
    }

    fun recordSync(videoSync: String?, fpsOverride: String?) {
        lastSync = "%s @ %s".format(
            videoSync ?: "?",
            fpsOverride?.takeIf { it.isNotBlank() && it != "0.000000" } ?: "NO FPS")
    }

    fun record(tier: String, resolution: String?, codec: String?) {
        lastStream = "%s %s %s".format(
            tier.uppercase(), resolution ?: "?", DecoderSupport.family(codec))
    }
}
