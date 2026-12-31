package com.cliftonia.fs42tv.ui

import com.cliftonia.fs42tv.schedule.ClockRotation
import com.cliftonia.fs42tv.schedule.Timetable
import com.cliftonia.fs42tv.sync.Channel
import com.cliftonia.fs42tv.tune.Tuned

/**
 * The strings the overlays draw.
 *
 * Pure Kotlin with no Android imports: this is the only part of the overlay work with
 * decisions in it, so it is the part worth testing. The views render what this returns.
 */
object ChannelLabels {

    const val YOUTUBE_REFUSING = "YOUTUBE IS REFUSING THIS TV"

    /**
     * The stand-by card's small line when nothing on [channel] can play. A YouTube channel says
     * so when the cause is YouTube refusing the television, because that is the whole dial at
     * once and no amount of surfing fixes it - "CHANNEL 7 UNAVAILABLE" on all ninety channels
     * sent the owner to ssh and adb to learn what the app already knew.
     */
    fun unavailableReason(channel: Channel, youtubeRefusing: Boolean): String =
        if (youtubeRefusing && channel.kind == "youtube") YOUTUBE_REFUSING
        else "CHANNEL ${channel.number} UNAVAILABLE"

    /**
     * Zero-padded so the heading does not change width as you surf.
     *
     * One space between number and name, not the two the box uses (`field_player.py:153`).
     * This is a deliberate divergence: at 27.5.sp monospace those two spaces read as a gulf
     * rather than a separator, which the box's smaller effective rendering never showed. The
     * picker keeps a wider gap because its number sits in a fixed-width field so the name
     * column stays straight past channel 100 - see [listRow].
     *
     * The title is used as published, not cleaned here. The server runs every title through
     * `fs42/yt_title.py` - the same cleaner the box's own OSD uses - so marketing tails, ALL
     * CAPS, emoji and hashtags are already gone by the time the app sees them. Cleaning again
     * on this side would be a second implementation of the same rules in a different language,
     * free to drift; and it would run too late anyway, since cleaning a string something else
     * already shortened cannot recover the segment that was cut off.
     *
     * The app did once clean titles itself, and the way that went is worth knowing before
     * reintroducing it: the rules assumed a title's identity is front-loaded, so they cut
     * everything after the first "|" and stripped a leading "Uploader: ". Both silently
     * destroyed the one piece of information distinguishing two videos on a channel - "Tom
     * and Jerry | Mega Episode: Golden Era Vol. 10 | Warner Classics" lost "Tom and Jerry"
     * outright. `yt_title.py` drops segments by what they SAY rather than where they sit,
     * which is why it survives contact with real titles where the positional rules did not.
     */
    fun bannerLines(tuned: Tuned): Pair<String, String> =
        "%02d %s".format(tuned.channel.number, tuned.channel.name.uppercase()) to
            tuned.stream.title.trim()

    /**
     * A picker row: channel number, channel name, and what is on it right now.
     *
     * Returned as two parts rather than one string, because the picker draws them very
     * differently: the channel in full-size capitals, what is on after a colon at about half the
     * size, in italics and dimmed.
     *
     * NOTHING is truncated here. An earlier version budgeted characters, which meant guessing
     * monospace glyph widths at two different font sizes and then converting between them - it
     * cut titles short with most of the row still empty. The picker gives the title whatever
     * width is left and lets Compose ellipsise at the real edge, which is the only thing that
     * actually knows how wide the text is. That is
     * a deliberate choice of contrast over size - people skim a guide rather than read it, and
     * varying the type size would vary the row height and break the vertical rhythm that makes
     * skimming possible. Same size, two brightnesses: the bright names form a scannable column
     * and the titles recede until the eye stops on one.
     *
     * An earlier version padded the name into a fixed column so titles lined up, which left a
     * ragged gap after every short channel name and read worse than the alignment was worth.
     *
     * The NUMBER still sits in a fixed-width field, because the dial runs past 100 and without
     * it every name after a three-digit channel steps one character right.
     *
     * [nowPlaying] is optional because a live channel has no clip list to read a title from, and
     * because a channel whose streams are all zero-duration has no "now" at all. Either way the
     * row degrades to number and name rather than showing an empty separator.
     */
    /**
     * The banner lines for a channel, worked out from the clock alone.
     *
     * The tuning path has [bannerLines], which reads an actual [Tuned]. This one needs no tune
     * at all: the clip list and the wall clock are enough to say what is on, which is what lets
     * the banner carry a programme title the instant a button is pressed rather than after the
     * network has answered.
     */
    fun bannerLinesFor(
        channel: Channel,
        nowSeconds: Long,
        timetable: Timetable = Timetable.PLAIN,
    ): Pair<String, String> {
        val line = "%02d %s".format(channel.number, channel.name.uppercase())
        // A clock channel asks the timetable, so the banner agrees with the tuner whatever the
        // Settings rows say. Anything else keeps the raw rotation over its placeholder durations
        // - the recorded behaviour for live feeds, see ChannelLabelsTest.
        val point = if (channel.rotation == "clock") {
            timetable.at(channel, nowSeconds)?.index
        } else {
            ClockRotation.playPointFor(channel.streams.map { it.duration }, nowSeconds)?.index
        }
        val title = point
            ?.let { channel.streams.getOrNull(it)?.title }
            .orEmpty()
            .trim()
        return line to title
    }

    /**
     * The guide's heading over each LIVE TV block and sub-block - "MOVIES — ACTION" - one entry
     * per channel: the heading to draw above that row, or null for none.
     *
     * A heading goes above the first channel of each run with the same block and sub-block, so a
     * dial without them - YouTube - has no headings at all. One pass, once per guide open: 800
     * rows cost nothing, and the list itself stays one item per channel, so every index the picker
     * and the tune pass around still means a channel.
     */
    fun headings(channels: List<Channel>): List<String?> {
        var previous: String? = null
        return channels.map { channel ->
            val heading = heading(channel)
            heading.takeIf { it != previous }.also { previous = heading }
        }
    }

    /**
     * "BLOCK — SUB", the block alone when the sub-block only repeats it ("Anime", "Sitcoms (USA)"
     * over "Sitcoms"), and a sub-block that begins with its block's name loses it ("Movies – Mixed"
     * reads MOVIES — MIXED). Null for a channel with no block.
     */
    fun heading(channel: Channel): String? {
        val block = channel.block?.trim()?.takeIf { it.isNotEmpty() } ?: return null
        var sub = channel.sub?.trim().orEmpty()
        if (sub.startsWith(block, ignoreCase = true)) {
            sub = sub.drop(block.length).trimStart(' ', '-', '–', '—', ':').trim()
        }
        val alone = sub.isEmpty() || block.startsWith(sub, ignoreCase = true)
        return if (alone) block.uppercase() else "${block.uppercase()} — ${sub.uppercase()}"
    }

    fun listRow(channel: Channel, nowPlaying: String? = null): Pair<String, String> {
        // Four wide, and one more than the digits past that: LIVE TV runs into the thousands,
        // where a fixed four would glue "1625" to the name.
        val number = "%02d".format(channel.number)
        val head = "CH " + number.padEnd(maxOf(4, number.length + 1)) + channel.name.uppercase()
        val title = nowPlaying?.trim().orEmpty()
        return if (title.isEmpty()) head to "" else "$head:" to title
    }
}
