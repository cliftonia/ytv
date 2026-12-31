package com.cliftonia.fs42tv.resolver

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/** Whether a health response means the server is worth asking. */
object Health {

    /**
     * True only when the server says both that it is up AND that its extractor works.
     *
     * The second half matters: the copy of yt-dlp on that machine sat broken for six months
     * without anything noticing, returning storyboards and no streams. A server in that state
     * answers every request with a 404, so a television that trusted mere liveness would wait for
     * it, fail, and resolve on its own anyway - strictly slower than never asking.
     *
     * The TOP-LEVEL `ok`, parsed rather than searched for: the reply also carries the extractor's
     * own `"ok":true` from its last hourly check, and a server refused since then says
     * `{"ok":false,"blocked":true,"extractor":{"ok":true}}` - which a search read as usable.
     */
    fun isUsable(body: String): Boolean = runCatching {
        Json.parseToJsonElement(body).jsonObject["ok"]?.jsonPrimitive?.booleanOrNull == true
    }.getOrDefault(false)
}

/**
 * The tiers in a server resolve response.
 *
 * Read by hand rather than with a json library, for the same reason [com.cliftonia.fs42tv.update
 * .UpdateCheck] is: Android STUBS org.json in JVM unit tests, so a parser written with it passes
 * its tests without ever having run. This is three fields and a regex is honest about that.
 */
object ServerTiers {

    private val TIER = { name: String ->
        Regex("\"$name\"\\s*:\\s*\\{([^}]*)\\}")
    }

    fun parse(
        body: String,
        ladder: List<String>,
        refused: Set<String>,
        videoId: String,
        nowSeconds: Long,
    ): ClipResolver.Resolved? {
        // Read once, outside the ladder loop: the caption belongs to the video, not to a
        // rendition of it.
        //
        // This field is why captions did nothing on the television at home. The accelerator
        // answers every resolve when it is reachable, so the on-device caption picking never ran
        // and the fast path had nowhere to carry a track - captions could only ever have worked
        // in the car, where the server is out of reach.
        //
        // Read whether or not the viewer wants captions, because reading it is free - the server
        // sends the field regardless and this only picks it out of a body already in hand. It
        // used to be conditional, which made the TOGGLE the thing that could not work: the clip
        // on screen was resolved with captions off, so it carried no track, and turning them on
        // could do nothing until the viewer left the channel and came back.
        val caption = field(body, "caption")
        PlaybackDiagnostics.recordCaptions(
            if (caption == null) "NONE ON THIS CLIP (server)" else "FOUND (server)"
        )
        for (name in ladder) {
            // A rung the CDN already refused this session will be refused again, whoever resolved
            // it. The server has no idea which urls this particular television has been turned
            // away from, so the skipping has to happen here.
            if (StreamResolver.refusedKey(videoId, name) in refused) continue
            val block = TIER(name).find(body)?.groupValues?.get(1) ?: continue
            val video = field(block, "video") ?: continue
            val audio = field(block, "audio")
            val expires = field(block, "expires")?.toLongOrNull() ?: 0L
            // The same margin the device applies to its own resolves, so a url is retired at the
            // same moment whichever path produced it.
            if (expires - SAFETY_MARGIN_SECONDS <= nowSeconds) continue
            // Top-level beside the tiers: loudness belongs to the clip, not to a rendition.
            val loudness = field(body, "loudness_db")?.toDoubleOrNull()
            return ClipResolver.Resolved(Progressive(video, audio, caption, loudness), expires, name)
        }
        return null
    }

    private fun field(block: String, name: String): String? {
        // json.dumps renders None as a bare null, and the character class happily captures the
        // word - which would flow onwards as the literal url "null". takeUnless keeps the
        // hand-rolled parser honest about absent values without growing into a JSON parser.
        return fieldRaw(block, name)?.takeUnless { it == "null" }
    }

    private fun fieldRaw(block: String, name: String): String? =
        Regex("\"$name\"\\s*:\\s*\"?([^\",}]+)\"?").find(block)?.groupValues?.get(1)
}
