package com.cliftonia.fs42tv.pluto

/**
 * Whether a frozen picture should give way to its break's commercials early.
 *
 * mpv loses a Pluto stream at the programme-to-bumper join (see ui/StallRecovery), just short of
 * the break the playlist has already announced. Waiting out the recovery's 6s and a reload's 9s
 * put 15s of frozen picture and stall pill in front of commercials that open in half a second.
 * Nothing is given up by going early: a reload joins at the live edge, past the same seconds of
 * programme.
 *
 * Commercials only, never the card: they leave the frozen stream behind, where a card would sit
 * over it. mpv only: Media3 recovers its own stalls.
 *
 * Pure: every clock is a parameter.
 */
object FrozenJoin {

    /**
     * How long the picture is frozen first: past a brief hiccup, and under the stall pill's own
     * wait (2.5s), so the pill is never drawn.
     */
    const val FROZEN_MILLIS = 2_000L

    /**
     * Frozen for [frozenMillis] at [onScreen], within a live join's distance of a confirmed break,
     * and the break not already over for anyone tuning in now ([BreakReturn]).
     */
    fun goEarly(view: BreakView, onScreen: Long, frozenMillis: Long, wallNow: Long): Boolean {
        val start = view.start ?: return false
        return frozenMillis >= FROZEN_MILLIS &&
            start - onScreen in 1..view.liveOffsetMillis && view.at(start).inBreak &&
            BreakReturn.decide(view, onScreen, wallNow, view.liveOffsetMillis) is BreakReturn.Verdict.After
    }
}
