package cn.esuny.nutrimemo.service

import cn.esuny.contracts.integration.v1.AnalysisModes
import cn.esuny.nutrimemo.config.CaptureProperties
import cn.esuny.nutrimemo.config.OssProperties
import cn.esuny.nutrimemo.handler.BusinessException
import cn.esuny.nutrimemo.identity.AuthenticatedUser
import cn.esuny.nutrimemo.model.*
import cn.esuny.nutrimemo.persistence.NutriRepository
import org.springframework.http.HttpStatus
import org.slf4j.MDC
import org.springframework.scheduling.annotation.Scheduled
import org.springframework.stereotype.Service
import org.springframework.transaction.annotation.Transactional
import software.amazon.awssdk.services.s3.S3Client
import software.amazon.awssdk.services.s3.model.DeleteObjectRequest
import software.amazon.awssdk.services.s3.model.GetObjectRequest
import software.amazon.awssdk.services.s3.model.HeadObjectRequest
import software.amazon.awssdk.services.s3.model.PutObjectRequest
import software.amazon.awssdk.services.s3.presigner.S3Presigner
import software.amazon.awssdk.services.s3.presigner.model.GetObjectPresignRequest
import software.amazon.awssdk.services.s3.presigner.model.PutObjectPresignRequest
import java.math.BigDecimal
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import java.util.UUID

private val MEAL_TYPES = setOf("breakfast", "lunch", "dinner", "snack", "other")

@Service
class NutriService(
    private val repository: NutriRepository,
    private val ids: SnowflakeIdGenerator,
    private val s3Client: S3Client,
    private val s3Presigner: S3Presigner,
    private val oss: OssProperties,
    private val capture: CaptureProperties
) {
    fun capturePolicy() = CapturePolicyView(10, oss.maxFileSize, oss.allowedContentTypes, capture.sessionTtl.seconds, capture.maxDraftSessions, capture.sessionTtl.seconds)

    @Transactional
    fun createCaptureSession(user: AuthenticatedUser, requestId: UUID, request: CaptureSessionCreateRequest): CaptureSessionView {
        validateTimezone(request.timezone)
        repository.sessionByRequest(user.userId, requestId)?.let { return captureView(it) }
        repository.lockUserDrafts(user.userId)
        if (repository.activeDraftCount(user.userId, OffsetDateTime.now()) >= capture.maxDraftSessions) conflict("未提交草稿已达上限，请先提交或取消一份草稿")
        val now = OffsetDateTime.now()
        val record = CaptureSessionRecord(UUID.randomUUID(), user.userId, requestId, "created", request.timezone.trim(), 10, now.plus(capture.sessionTtl), null, now, now)
        repository.insertSession(record)
        return captureView(repository.session(record.captureSessionId, user.userId)!!)
    }

    fun captureSession(user: AuthenticatedUser, id: UUID) = captureView(repository.session(id, user.userId) ?: notFound())

    fun captureDrafts(user: AuthenticatedUser): CaptureDraftPage {
        val drafts = repository.draftSessions(user.userId, OffsetDateTime.now()).map { session ->
            CaptureDraftSummaryView(
                session.captureSessionId,
                session.status,
                repository.confirmedImageCount(session.captureSessionId),
                session.maxImageCount,
                session.expiresAt,
                session.createdAt,
                session.updatedAt,
                repository.images(session.captureSessionId).filter { it.status == "confirmed" }.map(::imageView),
            )
        }
        return CaptureDraftPage(drafts, drafts.size)
    }

    @Transactional
    fun presignCaptureImage(user: AuthenticatedUser, sessionId: UUID, request: CaptureImagePresignRequest): PresignedUrlView {
        val session = mutableSession(user, sessionId)
        return presignImage(session, request, 1)
    }

    @Transactional
    fun presignMealImage(user: AuthenticatedUser, mealId: Long, request: CaptureImagePresignRequest): PresignedUrlView {
        val (_, session) = lockSupplement(user, mealId)
        return presignImage(session, request, repository.nextSupplementRound(session.captureSessionId))
    }

    private fun presignImage(session: CaptureSessionRecord, request: CaptureImagePresignRequest, round: Int): PresignedUrlView {
        if (request.contentType !in oss.allowedContentTypes || request.contentLength !in 1..oss.maxFileSize) bad("图片类型或大小不符合要求")
        val sessionId = session.captureSessionId
        if (round > 1) {
            val expiry = OffsetDateTime.now().minus(oss.presignedExpiration)
            repository.images(sessionId).filter {
                it.status == "pending" && (it.uploadRound < round || it.createdAt.isBefore(expiry))
            }.forEach { if (repository.deleteImage(it.imageId) > 0) deleteObject(it) }
        }
        val current = repository.images(sessionId)
        val reusable = current.firstOrNull { it.status == "deleted" }
        val slot = reusable?.slotNo ?: (1..session.maxImageCount).firstOrNull { candidate -> current.none { it.slotNo == candidate } } ?: bad("图片数量已达上限")
        val extension = request.fileName.substringAfterLast('.', "jpg").lowercase().replace(Regex("[^a-z0-9]"), "").ifBlank { "jpg" }
        val key = "nutri/${session.userId}/capture/$sessionId/${UUID.randomUUID()}.$extension"
        val imageId = ids.nextId()
        // 复用位置而非图片 ID，迟到的 confirm 或 AI 分类不能命中新文件。
        if (reusable != null && repository.removeDeletedSlot(reusable.imageId, sessionId) != 1) conflict("图片状态已变化")
        repository.insertImage(CaptureImageRecord(imageId, sessionId, slot, oss.bucket, key, request.contentType, request.contentLength, request.capturedAt, "pending", null, OffsetDateTime.now(), round))
        if (round == 1 && session.status == "created") repository.updateSessionStatus(sessionId, session.userId, "uploading")
        val signed = s3Presigner.presignPutObject(PutObjectPresignRequest.builder().signatureDuration(oss.presignedExpiration).putObjectRequest(PutObjectRequest.builder().bucket(oss.bucket).key(key).contentType(request.contentType).contentLength(request.contentLength).build()).build())
        return PresignedUrlView(imageId.toString(), signed.url().toString(), key, oss.presignedExpiration.seconds, mapOf("Content-Type" to request.contentType))
    }

    @Transactional
    fun confirmCaptureImage(user: AuthenticatedUser, sessionId: UUID, imageId: Long): CaptureImageView {
        mutableSession(user, sessionId)
        return confirmImage(sessionId, imageId, 1)
    }

    @Transactional
    fun confirmMealImage(user: AuthenticatedUser, mealId: Long, imageId: Long): CaptureImageView {
        val (_, session) = lockSupplement(user, mealId)
        return confirmImage(session.captureSessionId, imageId, repository.nextSupplementRound(session.captureSessionId))
    }

    private fun confirmImage(sessionId: UUID, imageId: Long, round: Int): CaptureImageView {
        val image = repository.image(imageId, sessionId) ?: notFound()
        if (image.status != "pending" || image.uploadRound != round) conflict("图片未处于本批次待确认状态")
        val head = try { s3Client.headObject(HeadObjectRequest.builder().bucket(image.bucket).key(image.objectKey).build()) } catch (_: Exception) { throw BusinessException(404, "图片不存在或上传失败", HttpStatus.NOT_FOUND) }
        if (head.contentType() != image.contentType || head.contentLength() != image.contentLength || image.contentLength !in 1..oss.maxFileSize) bad("图片类型或大小不符合要求")
        if (repository.confirmImage(imageId) == 0) conflict("图片状态已变化")
        return imageView(repository.image(imageId, sessionId)!!)
    }

    @Transactional
    fun deleteCaptureImage(user: AuthenticatedUser, sessionId: UUID, imageId: Long) {
        mutableSession(user, sessionId)
        val image = repository.image(imageId, sessionId)?.takeIf { it.status in setOf("pending", "confirmed") } ?: notFound()
        if (repository.deleteImage(imageId) == 0) conflict("图片状态已变化")
        deleteObject(image)
    }

    @Transactional
    fun submitCapture(user: AuthenticatedUser, sessionId: UUID, request: CaptureSubmitRequest): CaptureSubmissionView {
        val session = repository.sessionForUpdate(sessionId, user.userId) ?: notFound()
        if (session.expiresAt.isBefore(OffsetDateTime.now())) conflict("采集会话已过期")
        if (session.status !in setOf("created", "uploading")) {
            val existing = repository.mealByCaptureSession(sessionId, user.userId)
            if (existing != null) return CaptureSubmissionView(captureView(session), mealView(existing))
            conflict("当前会话不能提交识别")
        }
        if (repository.confirmedImageCount(sessionId) == 0) bad("请至少确认一张图片后再开始识别")
        validMealType(request.mealType)
        val consumedAt = repository.earliestConfirmedImageTime(sessionId) ?: session.createdAt
        val notes = request.notes?.trim()?.ifBlank { null }
        val mealId = ids.nextId()
        val meal = MealRecord(mealId, session.captureSessionId, user.userId, request.mealType, consumedAt, session.timezone, consumedAt.atZoneSameInstant(ZoneId.of(session.timezone)).toLocalDate(), notes, "queued", "active", OffsetDateTime.now(), OffsetDateTime.now())
        if (request.dinersCount !in 1..50) bad("共餐人数须为 1 至 50")
        repository.insertMeal(meal.copy(dinersCount = request.dinersCount))
        repository.updateSessionStatus(sessionId, user.userId, "ready_for_analysis", true)
        val eventId = UUID.randomUUID()
        repository.insertOutbox(eventId, sessionId, mealId, user.userId, MDC.get("traceId") ?: eventId.toString())
        repository.recalculateDaily(user.userId, meal.localDate, ids.nextId())
        return CaptureSubmissionView(captureView(repository.session(sessionId, user.userId)!!), mealView(repository.meal(mealId, user.userId)!!))
    }

    @Transactional
    fun retryCapture(user: AuthenticatedUser, sessionId: UUID): CaptureSubmissionView {
        val owner = repository.mealByCaptureSession(sessionId, user.userId) ?: notFound()
        val meal = repository.mealForUpdate(owner.mealId, user.userId)?.takeIf { it.status == "active" } ?: notFound()
        val session = repository.sessionForUpdate(sessionId, user.userId) ?: notFound()
        if (meal.analysisStatus !in setOf("failed", "needs_review") || session.status !in setOf("failed", "needs_review")) conflict("仅识别失败或需要复核的会话可以重试")
        if (repository.confirmedImageCount(sessionId) == 0) bad("会话没有可用于重试的已确认图片")
        val round = repository.nextSupplementRound(sessionId)
        if (repository.images(sessionId).any { it.status == "confirmed" && it.uploadRound == round }) conflict("已补充图片，请从餐次重新分析")
        if (repository.analysisReport(meal.mealId)?.reasonCode == "MISSING_BEFORE_MEAL_IMAGE")
            conflict("缺少餐前照片，请使用餐前照重新提交")
        repository.updateMealAnalysisStatus(meal.mealId, user.userId, "queued")
        repository.updateSessionStatus(sessionId, user.userId, "ready_for_analysis", true)
        val eventId = UUID.randomUUID()
        repository.insertOutbox(eventId, sessionId, meal.mealId, user.userId, MDC.get("traceId") ?: eventId.toString())
        return CaptureSubmissionView(captureView(repository.session(sessionId, user.userId)!!), mealView(repository.meal(meal.mealId, user.userId)!!))
    }

    private fun lockSupplement(user: AuthenticatedUser, mealId: Long): Pair<MealRecord, CaptureSessionRecord> {
        val meal = repository.mealForUpdate(mealId, user.userId)?.takeIf { it.status == "active" } ?: notFound()
        if (meal.analysisStatus !in setOf("failed", "needs_review", "completed") ||
            meal.portionRefinementStatus in setOf("queued", "analysing")) conflict("当前餐次不能补图或重新分析")
        val session = repository.sessionForUpdate(meal.captureSessionId, user.userId) ?: notFound()
        return meal to session
    }

    @Transactional
    fun reanalyzeMeal(user: AuthenticatedUser, mealId: Long): MealView {
        val (meal, session) = lockSupplement(user, mealId)
        val sessionId = session.captureSessionId
        val round = repository.nextSupplementRound(sessionId)
        if (repository.images(sessionId).none { it.uploadRound == round && it.status == "confirmed" })
            conflict("请先确认至少一张本次补充的图片")
        val mode = if (meal.analysisStatus == "completed") {
            if (repository.items(mealId).none { (it.estimatedWeightG?.signum() ?: 0) > 0 })
                conflict("没有可用于分量分析的已知重量菜品")
            if (repository.queueRefinement(mealId, user.userId) != 1) conflict("当前餐次不能进行分量分析")
            AnalysisModes.REFINEMENT
        } else {
            repository.updateMealAnalysisStatus(mealId, user.userId, "queued")
            repository.updateSessionStatus(sessionId, user.userId, "ready_for_analysis", true)
            AnalysisModes.FULL
        }
        val eventId = UUID.randomUUID()
        // 结果沿用此标识匹配补图轮次；客户端的 HTTP trace 可在不同请求间重复。
        repository.insertOutbox(eventId, sessionId, mealId, user.userId, eventId.toString(), mode)
        return meal(user, mealId)
    }

    @Transactional
    fun cancelCapture(user: AuthenticatedUser, sessionId: UUID) {
        val session = repository.sessionForUpdate(sessionId, user.userId) ?: notFound()
        val images = repository.images(session.captureSessionId).filter { it.status in setOf("pending", "confirmed") }
        if (repository.cancelSession(sessionId, user.userId) == 0) conflict("当前会话不能取消")
        images.forEach { repository.deleteImage(it.imageId); deleteObject(it) }
    }

    fun meals(user: AuthenticatedUser, from: LocalDate, to: LocalDate, type: String?, q: String?, page: Int, pageSize: Int): PageResult<MealHistoryItemView> {
        validRange(from, to); type?.let { validMealType(it) }; validPage(page, pageSize)
        val keyword = q?.trim()?.takeIf { it.isNotEmpty() }?.let { "%$it%" }
        val meals = repository.listMeals(user.userId, from, to, type, keyword, (page - 1) * pageSize, pageSize).map { meal -> MealHistoryItemView(meal.mealId.toString(), meal.mealType, meal.consumedAt, meal.localDate, meal.notes, meal.analysisStatus, repository.mealNutrients(meal.mealId)) }
        return PageResult(meals, page, pageSize, repository.countMeals(user.userId, from, to, type, keyword))
    }

    fun meal(user: AuthenticatedUser, id: Long) = mealView(repository.meal(id, user.userId)?.takeIf { it.status == "active" } ?: notFound())

    @Transactional
    fun patchMeal(user: AuthenticatedUser, id: Long, request: MealMetadataPatchRequest): MealView {
        val current = repository.mealForUpdate(id, user.userId)?.takeIf { it.status == "active" } ?: notFound()
        val mealType = request.mealType ?: current.mealType
        val consumedAt = request.consumedAt ?: current.consumedAt
        val timezone = request.timezone?.trim()?.ifBlank { current.timezone } ?: current.timezone
        validMealType(mealType)
        validateTimezone(timezone)
        if (consumedAt.isAfter(OffsetDateTime.now().plusMinutes(5))) bad("用餐时间不能晚于当前时间")
        val localDate = consumedAt.atZoneSameInstant(ZoneId.of(timezone)).toLocalDate()
        val updated = current.copy(mealType = mealType, consumedAt = consumedAt, timezone = timezone, localDate = localDate, notes = request.notes?.trim()?.ifBlank { null })
        repository.updateMeal(updated)
        repository.recalculateDaily(user.userId, current.localDate, ids.nextId())
        if (localDate != current.localDate) repository.recalculateDaily(user.userId, localDate, ids.nextId())
        return meal(user, id)
    }

    @Transactional
    fun patchMealPortions(user: AuthenticatedUser, id: Long, request: MealPortionsPatchRequest): MealView {
        val current = repository.mealForUpdate(id, user.userId)?.takeIf { it.status == "active" } ?: notFound()
        if (request.dinersCount != null && request.dinersCount !in 1..50) bad("共餐人数须为 1 至 50")
        if (request.items.isEmpty() && request.dinersCount == null) bad("请选择需要调整的菜品或共餐人数")
        val owned = repository.items(id).map { it.itemId }.toSet()
        val seen = mutableSetOf<Long>()
        request.items.forEach {
            if (it.itemId !in owned || !seen.add(it.itemId)) bad("菜品重复或不属于当前餐次")
            validateRatio(it.consumedRatio)
        }
        request.dinersCount?.let { repository.updateDiners(id, it) }
        request.items.forEach { repository.updatePortion(id, it) }
        repository.recalculateMeal(id)
        repository.recalculateDaily(user.userId, current.localDate, ids.nextId())
        return meal(user, id)
    }

    private fun validateRatio(value: BigDecimal) {
        if (value.signum() < 0 || value > BigDecimal("3")) bad("食用比例须在 0% 至 300% 之间")
    }

    @Transactional
    fun replaceMeal(user: AuthenticatedUser, id: Long, request: MealCorrectionRequest): MealView {
        val current = repository.mealForUpdate(id, user.userId)?.takeIf { it.status == "active" } ?: notFound()
        validMealType(request.mealType); validateTimezone(request.timezone)
        if (request.consumedAt.isAfter(OffsetDateTime.now().plusMinutes(5))) bad("用餐时间不能晚于当前时间")
        val existingItemIds = repository.items(id).map { it.itemId }.toSet()
        val requestItemIds = request.items.mapNotNull { it.itemId }
        if (requestItemIds.size != requestItemIds.toSet().size || requestItemIds.any { it !in existingItemIds }) bad("餐食条目不属于当前餐次")
        request.items.forEach { item ->
            validateRatio(item.consumedRatio)
            val itemCodes = item.nutrients.map { it.nutrientCode.trim().uppercase() }
            if (itemCodes.size != itemCodes.toSet().size) bad("同一条目中的营养素编码不能重复")
        }
        val codes = request.items.flatMap { it.nutrients }.map { it.nutrientCode.trim().uppercase() }
        val definitions = repository.nutrientsByCodes(codes).associateBy { it.nutrientCode }
        if (definitions.size != codes.toSet().size || definitions.values.any { !it.active }) bad("包含不存在或已停用的营养素编码")
        val localDate = request.consumedAt.atZoneSameInstant(ZoneId.of(request.timezone)).toLocalDate()
        val updated = current.copy(mealType = request.mealType, consumedAt = request.consumedAt, timezone = request.timezone.trim(), localDate = localDate, notes = request.notes?.trim()?.ifBlank { null }, analysisStatus = if (request.items.isNotEmpty()) "completed" else current.analysisStatus)
        repository.updateMeal(updated)
        repository.updatePortionBasis(id, "manual")
        val items = request.items.mapIndexed { index, item ->
            MealItemRecord(item.itemId ?: ids.nextId(), id, index + 1, item.displayName.trim(), item.estimatedWeightG,
                null, "manual", true, item.notes?.trim()?.ifBlank { null }, consumedRatio = item.consumedRatio,
                ratioSource = "user_adjusted", isSoloPortion = item.isSoloPortion)
        }
        val values = items.zip(request.items).associate { (item, input) -> item.itemId to input.nutrients.map { nutrient -> definitions.getValue(nutrient.nutrientCode.trim().uppercase()) to nutrient.amount } }
        repository.replaceItems(id, items, values)
        repository.recalculateDaily(user.userId, current.localDate, ids.nextId())
        if (localDate != current.localDate) repository.recalculateDaily(user.userId, localDate, ids.nextId())
        return meal(user, id)
    }

    @Transactional
    fun deleteMeal(user: AuthenticatedUser, id: Long) {
        val current = repository.meal(id, user.userId)?.takeIf { it.status == "active" } ?: notFound()
        repository.deleteMeal(id, user.userId)
        repository.recalculateDaily(user.userId, current.localDate, ids.nextId())
    }

    fun dailySummary(user: AuthenticatedUser, date: LocalDate) = daily(user.userId, date)
    fun dailyTrend(user: AuthenticatedUser, from: LocalDate, to: LocalDate): DailyTrendView {
        validRange(from, to)
        return DailyTrendView(from, to, generateSequence(from) { if (it < to) it.plusDays(1) else null }.map { daily(user.userId, it) }.toList())
    }

    @Scheduled(fixedDelayString = "\${nutri.capture.cleanup-interval:15m}")
    @Transactional
    fun expireCaptureSessions() {
        repository.expiredSessions(OffsetDateTime.now()).forEach { session ->
            val images = repository.images(session.captureSessionId).filter { it.status in setOf("pending", "confirmed") }
            if (repository.expireSession(session.captureSessionId) > 0) { repository.expireImages(session.captureSessionId); images.forEach(::deleteObject) }
        }
    }

    private fun mutableSession(user: AuthenticatedUser, id: UUID): CaptureSessionRecord {
        val session = repository.sessionForUpdate(id, user.userId) ?: notFound()
        if (session.expiresAt.isBefore(OffsetDateTime.now())) conflict("采集会话已过期")
        if (session.status !in setOf("created", "uploading")) conflict("当前会话不能修改图片")
        return session
    }
    private fun captureView(value: CaptureSessionRecord) = CaptureSessionView(value.captureSessionId, value.status, value.timezone, value.maxImageCount, value.expiresAt, value.analysisRequestedAt, repository.images(value.captureSessionId).map(::imageView), value.createdAt, value.updatedAt)
    private fun imageView(value: CaptureImageRecord): CaptureImageView {
        val preview = if (value.status == "confirmed") {
            try {
                val signed = s3Presigner.presignGetObject(GetObjectPresignRequest.builder()
                    .signatureDuration(oss.presignedExpiration)
                    .getObjectRequest(GetObjectRequest.builder().bucket(value.bucket).key(value.objectKey).build())
                    .build())
                signed.url().toString() to oss.presignedExpiration.seconds
            } catch (_: Exception) { null to null }
        } else null to null
        return CaptureImageView(value.imageId.toString(), value.slotNo, value.objectKey, value.contentType, value.contentLength, value.capturedAt, value.status, value.createdAt, preview.first, preview.second, value.uploadRound, value.aiDetectedStage)
    }
    private fun mealView(value: MealRecord): MealView {
        val items = repository.items(value.mealId).map { item ->
            MealItemView(
                item.itemId.toString(), item.sequenceNo, item.displayName, item.estimatedWeightG, item.confidence,
                item.dataSource, item.userCorrected, item.notes, repository.itemNutrients(item.itemId),
                item.leftoverWeightG, item.aiConsumedRatio, item.consumedRatio, item.consumedWeightG,
                item.ratioSource, item.isSoloPortion, repository.baseNutrients(item.itemId),
            )
        }
        val report = repository.analysisReport(value.mealId)?.let {
            MealAnalysisReportView(
                it.status, it.overallConfidence, it.resultVersion, it.reasonCode, it.reasonMessage, it.analyzedAt,
            )
        }
        return MealView(
            value.mealId.toString(), value.captureSessionId, value.mealType, value.consumedAt, value.timezone,
            value.localDate, value.notes, value.analysisStatus, items, repository.mealNutrients(value.mealId),
            report, value.createdAt, value.updatedAt, value.dinersCount, value.portionBasis,
            value.portionRefinementStatus, value.portionRefinementMessage,
            repository.images(value.captureSessionId).filter { it.status == "confirmed" }.map(::imageView),
        )
    }
    private fun daily(userId: UUID, date: LocalDate): DailySummaryView { val rows = repository.summaryRows(userId, date); if (rows.isEmpty()) return DailySummaryView(date, 0, emptyList(), emptyList(), OffsetDateTime.now()); val nutrients = rows.filter { it[2] != null }.map { NutrientValue(it[2] as String, it[3] as String, it[4] as String, it[5] as BigDecimal) }; val breakdown = repository.breakdownRows(userId, date).groupBy { it[0] as String }.map { (type, values) -> DailyMealBreakdown(type, values.first()[1] as Int, values.map { NutrientValue(it[2] as String, it[3] as String, it[4] as String, it[5] as BigDecimal) }) }; return DailySummaryView(date, rows.first()[0] as Int, nutrients, breakdown, rows.first()[1] as OffsetDateTime) }
    private fun deleteObject(image: CaptureImageRecord) { try { s3Client.deleteObject(DeleteObjectRequest.builder().bucket(image.bucket).key(image.objectKey).build()) } catch (_: Exception) { } }
    private fun validateTimezone(value: String) { try { ZoneId.of(value) } catch (_: Exception) { bad("timezone 必须是有效 IANA 时区") } }
    private fun validMealType(value: String) { if (value !in MEAL_TYPES) bad("mealType 值无效") }
    private fun validRange(from: LocalDate, to: LocalDate) { if (to < from || java.time.temporal.ChronoUnit.DAYS.between(from, to) > 366) bad("日期范围无效") }
    private fun validPage(page: Int, size: Int) { if (page < 1 || size !in 1..100) bad("分页参数无效") }
    private fun bad(message: String): Nothing = throw BusinessException(400, message)
    private fun conflict(message: String): Nothing = throw BusinessException(409, message, HttpStatus.CONFLICT)
    private fun notFound(): Nothing = throw BusinessException(404, "资源不存在", HttpStatus.NOT_FOUND)
}
