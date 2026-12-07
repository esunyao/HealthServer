package cn.esuny.nutrimemo.internal

import cn.esuny.contracts.integration.v1.AnalysisModes
import cn.esuny.nutrimemo.config.OssProperties
import cn.esuny.nutrimemo.persistence.NutriRepository
import com.fasterxml.jackson.annotation.JsonInclude
import com.fasterxml.jackson.annotation.JsonUnwrapped
import com.fasterxml.jackson.annotation.JsonProperty
import jakarta.validation.Valid
import jakarta.validation.constraints.NotNull
import jakarta.validation.constraints.Size
import org.springframework.http.HttpStatus
import org.springframework.security.oauth2.server.resource.authentication.JwtAuthenticationToken
import org.springframework.stereotype.Service
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RestController
import org.springframework.web.server.ResponseStatusException
import software.amazon.awssdk.services.s3.model.GetObjectRequest
import software.amazon.awssdk.services.s3.presigner.S3Presigner
import software.amazon.awssdk.services.s3.presigner.model.GetObjectPresignRequest
import java.time.OffsetDateTime
import java.math.BigDecimal
import java.util.UUID

data class CaptureAnalysisContextRequest(
    @field:NotNull @JsonProperty("subject_id") val subjectId: UUID,
    @field:NotNull @JsonProperty("capture_session_id") val captureSessionId: UUID,
    @field:NotNull @JsonProperty("meal_id") val mealId: Long,
    @field:NotNull @JsonProperty("task_id") val taskId: UUID,
    @JsonProperty("include_meal_notes") val includeMealNotes: Boolean = false,
    @JsonProperty("analysis_mode") val analysisMode: String? = null,
)

data class CaptureAnalysisContextResponse(
    @JsonProperty("capture_session_id") val captureSessionId: UUID,
    @JsonProperty("meal_id") val mealId: Long,
    @JsonProperty("meal_type") val mealType: String,
    @JsonProperty("consumed_at") val consumedAt: OffsetDateTime,
    val timezone: String,
    @get:JsonInclude(JsonInclude.Include.NON_NULL)
    @field:Size(max = 1000) val notes: String?,
    @JsonProperty("image_urls") val imageUrls: List<ConfirmedImageContext>,
    @get:JsonInclude(JsonInclude.Include.NON_NULL)
    @JsonProperty("analysis_mode") val analysisMode: String? = null,
    @get:JsonInclude(JsonInclude.Include.NON_NULL)
    @JsonProperty("existing_items") val existingItems: List<ExistingItemContext>? = null,
)

data class ExistingItemContext(
    @JsonProperty("item_id") val itemId: Long,
    @JsonProperty("display_name") val displayName: String,
    @JsonProperty("serving_weight_g") val servingWeightG: BigDecimal,
)

data class ImageAnalysisFields(
    @JsonProperty("image_id") val imageId: Long,
    @JsonProperty("upload_round") val uploadRound: Int,
    @get:JsonInclude(JsonInclude.Include.ALWAYS)
    @JsonProperty("ai_detected_stage") val aiDetectedStage: String?,
)

data class ConfirmedImageContext(
    @JsonProperty("content_type") val contentType: String,
    @JsonProperty("content_length") val contentLength: Long,
    @JsonProperty("captured_at") val capturedAt: OffsetDateTime?,
    val url: String,
    @JsonProperty("expires_in_seconds") val expiresInSeconds: Long,
    @get:JsonUnwrapped val analysis: ImageAnalysisFields? = null,
)

@Service
class CaptureAnalysisContextService(
    private val repository: NutriRepository,
    private val presigner: S3Presigner,
    private val oss: OssProperties,
) {
    fun get(request: CaptureAnalysisContextRequest): CaptureAnalysisContextResponse {
        val mode = request.analysisMode
        if (mode != null && mode !in setOf(AnalysisModes.FULL, AnalysisModes.REFINEMENT))
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "Unknown analysis_mode")
        val session = repository.session(request.captureSessionId, request.subjectId)
            ?: throw ResponseStatusException(HttpStatus.NOT_FOUND)
        val meal = repository.meal(request.mealId, request.subjectId)
            ?.takeIf { it.captureSessionId == session.captureSessionId && it.status == "active" }
            ?: throw ResponseStatusException(HttpStatus.NOT_FOUND)
        val images = repository.images(session.captureSessionId)
            .filter { it.status == "confirmed" }
            .map { image ->
                val signed = presigner.presignGetObject(
                    GetObjectPresignRequest.builder()
                        .signatureDuration(oss.presignedExpiration)
                        .getObjectRequest(GetObjectRequest.builder().bucket(image.bucket).key(image.objectKey).build())
                        .build(),
                )
                ConfirmedImageContext(
                    contentType = image.contentType,
                    contentLength = image.contentLength,
                    capturedAt = image.capturedAt,
                    url = signed.url().toString(),
                    expiresInSeconds = oss.presignedExpiration.seconds,
                    analysis = mode?.let { ImageAnalysisFields(image.imageId, image.uploadRound, image.aiDetectedStage) },
                )
            }
        if (images.isEmpty()) throw ResponseStatusException(HttpStatus.CONFLICT, "No confirmed capture images")
        val items = when (mode) {
            null -> null
            AnalysisModes.REFINEMENT -> repository.items(meal.mealId).mapNotNull { item ->
                item.estimatedWeightG?.takeIf { it.signum() > 0 }?.let { ExistingItemContext(item.itemId, item.displayName, it) }
            }.ifEmpty { throw ResponseStatusException(HttpStatus.CONFLICT, "No weighted existing items") }
            else -> emptyList()
        }
        return CaptureAnalysisContextResponse(
            session.captureSessionId,
            meal.mealId,
            meal.mealType,
            meal.consumedAt,
            meal.timezone,
            if (request.includeMealNotes) meal.notes else null,
            images,
            mode, items,
        )
    }
}

@RestController
@RequestMapping("/internal/v1/analysis-context")
class CaptureAnalysisContextController(
    private val service: CaptureAnalysisContextService,
    private val security: NutriInternalSecurityProperties,
) {
    @PostMapping("/capture")
    fun getCaptureContext(
        @Valid @RequestBody request: CaptureAnalysisContextRequest,
        authentication: JwtAuthenticationToken,
    ): CaptureAnalysisContextResponse {
        val caller = authentication.token.getClaimAsString("azp")
            ?: authentication.token.getClaimAsString("client_id")
        require(caller == security.allowedHealthMindClientId) { "Internal caller is not HealthMind" }
        return service.get(request)
    }
}
