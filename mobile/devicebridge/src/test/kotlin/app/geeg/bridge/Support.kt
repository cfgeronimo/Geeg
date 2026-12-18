package app.geeg.bridge

import com.networknt.schema.InputFormat
import com.networknt.schema.Schema
import com.networknt.schema.SchemaLocation
import com.networknt.schema.SchemaRegistry
import com.networknt.schema.SpecificationVersion
import java.io.File
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject

/** The repository, so that the tests read the same schemas and examples as the Rust tests. */
object Repo {
    val root: File = File(System.getProperty("geeg.repo") ?: error("geeg.repo is not set: run the tests through Gradle"))
    val protocol: File = File(root, "protocol/v1")

    fun json(relative: String): JsonObject = Json.parseToJsonElement(File(protocol, relative).readText()) as JsonObject
}

/**
 * The protocol's JSON Schemas, read from protocol/v1 and handed to the validator by their own
 * ids, so nothing is fetched from a network.
 */
object Schemas {
    private const val BASE = "https://protocol.geeg.invalid/v1/"

    private val registry: SchemaRegistry = run {
        val files = Repo.protocol.listFiles { file -> file.name.endsWith(".schema.json") }!!
        val byId = files.associate { BASE + it.name to it.readText() }
        SchemaRegistry.withDefaultDialect(SpecificationVersion.DRAFT_2020_12) { builder -> builder.schemas(byId) }
    }

    private val cache = HashMap<String, Schema>()

    /** The names of the schema files, without `.schema.json`. */
    val stems: List<String> = Repo.protocol.listFiles { file -> file.name.endsWith(".schema.json") }!!.map { it.name.removeSuffix(".schema.json") }.sorted()

    private fun schema(stem: String): Schema = cache.getOrPut(stem) { registry.getSchema(SchemaLocation.of("$BASE$stem.schema.json")) }

    /** What is wrong with the text under one schema. Empty when it passes. */
    fun problems(stem: String, text: String): List<String> = schema(stem).validate(text, InputFormat.JSON).map { it.toString() }

    /** What is wrong with a whole message: the frame and, by its type, the body. */
    fun frameProblems(frame: Frame): List<String> = problems("frame", frame.toText())
}
