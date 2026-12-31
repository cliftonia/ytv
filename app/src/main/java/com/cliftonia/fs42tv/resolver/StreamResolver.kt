package com.cliftonia.fs42tv.resolver


/**
 * The names for a refused rung of a clip, shared by the 403 fallback and every resolver.
 *
 * This file once also read a published cache of signed urls (`urls.json`). Nothing has published
 * one since the lineup moved to GitHub - a signed url lasts six hours, a nightly file does not -
 * and that path was removed in December 2026 after a year of being reached only from tests.
 *
 * [refusedKey] holds "<id>/<tier>": per TIER, not per video, and that distinction is the whole
 * point. A signed url can come back 403 while still inside its stated expiry; condemning the
 * whole clip for it throws away the sd rung that would have played.
 */
object StreamResolver {

    /** The key used to remember one refused tier of one clip. */
    fun refusedKey(videoId: String, tier: String): String = "$videoId/$tier"

    /**
     * Whether every rung of [ladder] is already refused for [videoId] - in which case every
     * resolver must answer null, because each skips refused rungs, and asking one only pays for
     * that answer: 2.4s of extraction on the device, a round trip to the server.
     *
     * An empty ladder is not "all refused": there is nothing to have refused, and treating it as
     * condemnation would skip every clip on the dial.
     */
    fun allRefused(videoId: String, ladder: List<String>, refused: Set<String>): Boolean =
        ladder.isNotEmpty() && ladder.all { refusedKey(videoId, it) in refused }
}
