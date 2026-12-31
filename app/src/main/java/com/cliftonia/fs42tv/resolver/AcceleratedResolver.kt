package com.cliftonia.fs42tv.resolver

import android.util.Log

/**
 * Uses a resolve accelerator when one can be reached, and the device otherwise.
 *
 * The whole conditional, in one place, so neither half has to know the other exists. Measured:
 * 5ms through the server against 2374ms on the device, which is most of what a channel change
 * costs before the player is even involved.
 *
 * The fallback is the point, not a safety net bolted on. One of these televisions lives in a car
 * on a phone hotspot and will usually be nowhere near the server; it must behave exactly as it
 * does today, which is to resolve for itself and be a couple of seconds slower. The other sits on
 * the same network as the server and should be instant. The same build does both, decided per
 * tune, with no setting to get wrong.
 */
class AcceleratedResolver(
    /**
     * In preference order, asked in turn until one is healthy. Two addresses for one server:
     * the LAN one answers in single-digit milliseconds when the television is at home, and the
     * tailnet one is the same machine for anything that can reach the tailnet. Their health is
     * read, never probed, on this path - see [probe].
     */
    private val servers: List<ServerResolver>,
    private val device: ClipResolver,
    /**
     * A provider rather than a value so the MediaCodecList walk happens on the resolve path's
     * executor, not on the main thread at construction. [AndroidDecoders] caches, so it runs
     * once.
     */
    private val decoders: () -> DecoderSupport = { AndroidDecoders.support() },
    /**
     * Keeps the servers' health current in the background. Null in tests that probe by hand.
     */
    private val probe: AcceleratorProbe? = null,
) : ClipResolver {

    /**
     * The ladder with every rung this device cannot decode removed - for the SERVER path only.
     *
     * The device path already asks the decoders per stream, but the server's response is opaque:
     * it names tiers, not codecs, so with the 4K ladder selected it happily hands a 2160p VP9
     * url to a panel whose VP9 decoder tops out at 1080 - which plays as a black frame or a
     * crash. A rung survives if ANY codec family can decode the band's upper bound; upper bound
     * because the response does not say which height inside the band it chose, and refusing on
     * the worst case is the only answer that never hands over an unplayable url.
     */
    private fun decodableLadder(ladder: List<String>): List<String> = ladder.filter { tier ->
        val top = TierBands.bandFor(tier)?.last ?: return@filter true
        val support = decoders()
        listOf(DecoderSupport.AVC, DecoderSupport.VP9, DecoderSupport.AV1, DecoderSupport.HEVC)
            .any { support.canPlay(it, top) }
    }

    override fun resolveDetailed(
        videoId: String,
        nowSeconds: Long,
        ladder: List<String>,
        refused: Set<String>,
    ): ClipResolver.Resolved? {
        // Cleared BEFORE anything is asked, so what the caller reads afterwards is this call's
        // outcome and never an older one's: a device failure arrives with its exception through
        // DeviceResolver's callback, wired in [forDial], and anything else leaves it clear.
        PlaybackDiagnostics.recordExtraction(null)
        // Both halves skip refused rungs, so with every rung refused both must return null -
        // after a server round trip or seconds of extraction. Known before asking either.
        if (StreamResolver.allRefused(videoId, ladder, refused)) {
            Log.d("fs42", "every rung of $videoId is refused; not resolving")
            return null
        }
        // Asked first and answered from the last background probe, so an unreachable server
        // costs nothing per tune. Probing here paid a connection timeout per address every
        // thirty seconds, in front of the channel change - an accelerator that made the car's
        // dial slower.
        var anyAvailable = false
        for (server in servers) {
            if (!server.isAvailable()) continue
            anyAvailable = true
            server.resolveDetailed(videoId, nowSeconds, decodableLadder(ladder), refused)?.let {
                PlaybackDiagnostics.recordSource("server")
                return it
            }
            // A miss is ordinary rather than a fault: the server pre-warms what is on air, and a
            // clip reached some other way - a dead-clip skip, a clip that rolled over early - is
            // simply not in its cache yet.
            Log.d("fs42", "server had nothing for $videoId; resolving here")
            break
        }
        // Nothing usable: ask for a fresh look in the background, without waiting for it. This
        // is what makes the dial fast again soon after coming home - the next tune but one
        // finds the server - while the probe's own backoff keeps the car from probing idly.
        if (!anyAvailable) probe?.nudge()
        PlaybackDiagnostics.recordSource("device")
        return device.resolveDetailed(videoId, nowSeconds, ladder, refused)
    }

    /**
     * The first server that answered its last health check, or null - never a network call. The
     * break commercials ask it where the home server's copy of a reel is (ads/AdMirror), and the
     * US relay where to relay through. Reachable, not usable: neither needs the server's YouTube
     * extractor, so a YouTube block must not take them down with it.
     */
    fun availableServer(): String? = servers.firstOrNull { it.isReachable() }?.baseUrl

    /** Stops the background probing; the activity calls it on destroy. */
    fun close() {
        probe?.stop()
    }

    companion object {
        /**
         * The resolve accelerator's two addresses, in preference order - one machine, two
         * networks.
         *
         * The LAN address first: at home it answers in single-digit milliseconds, and the LAN is
         * where both televisions actually live. The tailnet address is the same box for anything
         * that can reach the tailnet. Optional by construction - the television in the car
         * reaches neither and must not care. Hard-wired rather than configurable because there
         * is exactly one of these and a setting would only be another thing to get wrong.
         *
         * If these move, `network_security_config.xml` moves with them: its cleartext whitelist
         * once still named a wiped box, and Android refused every health check before a packet
         * left the device.
         */
        val RESOLVE_SERVERS = listOf(
            "http://192.168.4.58:4243",
            "http://100.74.3.68:4243",
        )

        /**
         * The resolver the dial runs on. Cheap to call on the main thread: nothing here touches
         * the network or the codec list - the first health probe is queued on its own thread.
         */
        fun forDial(): AcceleratedResolver {
            val servers = RESOLVE_SERVERS.map(ServerResolver::overHttp)
            val probe = AcceleratorProbe.onOwnThread(servers).also { it.start() }
            val device = DeviceResolver(onExtractionFailure = { _, error ->
                PlaybackDiagnostics.recordExtraction(
                    ResolveFailure.classify(error),
                    offline = generateSequence(error) { it.cause }.take(8).any { it is java.io.IOException },
                )
            })
            return AcceleratedResolver(servers = servers, device = device, probe = probe)
        }
    }
}
