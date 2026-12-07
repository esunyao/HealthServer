package cn.esuny.healthmind.application.port.out

import cn.esuny.healthmind.domain.task.FailureCategory
import cn.esuny.healthmind.domain.task.TaskExecution
import tools.jackson.databind.JsonNode
import java.util.UUID

data class RequiredToolSnapshot(val toolCode: String, val major: Int, val minimumMinor: Int) {
    fun accepts(version: String?): Boolean {
        val parts = version?.split('.') ?: return false
        return parts.size == 2 && parts[0].toIntOrNull() == major &&
            (parts[1].toIntOrNull() ?: -1) >= minimumMinor
    }
}

/** Translates a task result into the integration event owned by that task type. */
interface TaskOutcomePort {
    fun completedEvent(command: TaskExecution, result: JsonNode): TaskOutboxMessage

    fun failedEvent(command: TaskExecution, category: FailureCategory, code: String, message: String): TaskOutboxMessage

    fun reviewRequiredEvent(command: TaskExecution, reasonCode: String, message: String): TaskOutboxMessage
}

data class TaskOutboxMessage(
    val eventId: UUID,
    val eventType: String,
    val schemaVersion: String,
    val destinationKey: String,
    val partitionKey: String,
    val payload: JsonNode,
)
