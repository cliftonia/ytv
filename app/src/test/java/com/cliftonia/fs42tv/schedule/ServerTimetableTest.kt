package com.cliftonia.fs42tv.schedule

import com.cliftonia.fs42tv.sync.Channel
import com.cliftonia.fs42tv.sync.DialContract
import com.cliftonia.fs42tv.tune.Tuner
import com.cliftonia.fs42tv.ui.Features
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import org.junit.Assert.assertEquals
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.time.ZoneId

/**
 * Keeps the resolve server's copy of the timetable honest.
 *
 * `tools/accelerator/ytv_resolve.py` warms the clips the televisions are about to ask for, so it
 * carries the half-hour schedule again in Python. Two copies of one rule drift; this is what
 * notices. `tools/accelerator/timetable_golden.json` holds a slice of the real dial, some awkward
 * channels, a list of instants in several zones, and what THIS code - the app, on its default
 * settings - says is on at each. The test here fails when the app stops giving those answers;
 * `test_ytv_resolve.py` fails when the Python does. A change to the schedule therefore breaks
 * this first, and the way out is to rewrite the answers and then make the Python reach them:
 *
 *   YTV_TIMETABLE_ASK=tools/accelerator/timetable_golden.json \
 *   YTV_TIMETABLE_OUT=tools/accelerator/timetable_golden.json \
 *   ./gradlew :app:testDebugUnitTest --tests '*ServerTimetableTest*' --rerun-tasks
 *
 * (paths from the repository root, or absolute). The same two variables answer any other file
 * of the same shape - the whole published lineup at a thousand instants, say.
 */
class ServerTimetableTest {

    /** A television nobody has touched the Settings of: every row at its default. */
    private val defaults = Features(read = { _, default -> default }, write = { _, _ -> })

    private fun timetable(zone: ZoneId) = Timetable(
        skipsOn = { defaults.isOn(Features.Flag.SKIP_SPONSORS) },
        halfHourOn = { defaults.isOn(Features.Flag.SCHEDULE) },
        zone = { zone },
    )

    /**
     * For one channel at one instant: the stream on air (for a card, the one it announces), when
     * that stops being on air, the stream the schedule has at that moment - what the app plays
     * next - and the NEXT line's programme and start. -1 wherever the app has no answer.
     */
    private fun answer(table: Timetable, channel: Channel, now: Long): JsonArray {
        val tuned = Tuner.tune(channel, now, table)
        val ends = tuned?.card?.until ?: tuned?.endsAt
        val then = ends?.let { Tuner.tune(channel, it, table) }
        val next = table.upNext(channel, now)
        return JsonArray(
            listOf<Number>(
                tuned?.streamIndex ?: -1, ends ?: -1, then?.streamIndex ?: -1,
                next?.first ?: -1, next?.second ?: -1,
            ).map { JsonPrimitive(it) },
        )
    }

    /** Answers for every youtube channel of the file's dial, per zone, per instant. */
    private fun answers(root: JsonObject): JsonArray {
        val channels = DialContract.parseDial(root.getValue("dial").toString()).channels
            .filter { it.kind == "youtube" }
        return JsonArray(root.getValue("asks").jsonArray.map { ask ->
            val table = timetable(ZoneId.of(ask.jsonObject.getValue("zone").jsonPrimitive.content))
            JsonArray(ask.jsonObject.getValue("moments").jsonArray.map { moment ->
                JsonArray(channels.map { answer(table, it, moment.jsonPrimitive.long) })
            })
        })
    }

    /** [path] as given, or under the nearest folder above the working one that has it. */
    private fun find(path: String): File =
        generateSequence(File("").absoluteFile) { it.parentFile }.map { File(it, path) }
            .firstOrNull { it.exists() } ?: File(path).absoluteFile

    private fun read(file: File): JsonObject = Json.parseToJsonElement(file.readText()).jsonObject

    @Test
    fun `the answers the server is tested against are still the app's`() {
        val golden = read(find("tools/accelerator/timetable_golden.json"))
        val expected = golden.getValue("answers").jsonArray
        val actual = answers(golden)
        // Zone by zone, instant by instant: one differing channel should not print the file.
        expected.zip(actual).forEachIndexed { ask, (wantZone, gotZone) ->
            wantZone.jsonArray.zip(gotZone.jsonArray).forEachIndexed { moment, (want, got) ->
                assertEquals("ask $ask, moment $moment", want.toString(), got.toString())
            }
        }
        assertEquals(expected.size, actual.size)
        assertEquals(expected.sumOf { it.jsonArray.size }, actual.sumOf { it.jsonArray.size })
    }

    @Test
    fun `write the app's answers to a file of questions`() {
        val ask = System.getenv("YTV_TIMETABLE_ASK")
        val out = System.getenv("YTV_TIMETABLE_OUT")
        assumeTrue(ask != null && out != null)
        val root = read(find(ask!!))
        val answered: Map<String, JsonElement> = root + ("answers" to answers(root))
        val target = File(out!!).takeIf { it.isAbsolute } ?: find(out)
        target.writeText(JsonObject(answered).toString() + "\n")
    }
}
