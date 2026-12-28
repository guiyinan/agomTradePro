function continuationBodyAcknowledgedParams(action, params, isTarget, confirmed) {
    // A protected handoff uses its explicit modal instead of a second acknowledgement
    // form. Preflight stays false; only that modal's actual confirm click binds true.
    const hasBodyAcknowledgement = isTarget && action.confirmation_required === true
        && (action.fields || []).some(field => field.key === "confirmed"
            && String(field.binding || "body").toLowerCase() === "body"
            && field.value_type === "boolean");
    return hasBodyAcknowledgement ? { ...params, confirmed: confirmed === true } : params;
}

function showContinuationRecovery(action, sourceActionKey, message) {
    const sourceAction = currentAction(sourceActionKey);
    els.main.innerHTML = `
        <section class="tui-entry-state" role="alert">
            <div class="tui-view-status">需要重新准备</div>
            <div class="tui-entry-copy">
                <strong>${escapeHtml(message)}</strong>
                <p>后续操作需要当前标签页中仍有效的预览结果。</p>
            </div>
            ${sourceAction ? `
                <div class="tui-entry-actions">
                    <button type="button" data-continuation-source>${escapeHtml(sourceAction.label)}</button>
                </div>
            ` : ""}
        </section>
    `;
    els.main.querySelector("[data-continuation-source]")?.addEventListener("click", () => {
        runAction(sourceAction.key, actionFormElement(sourceAction));
    });
    setStatus("等待重新准备");
}

function renderContinuationFailure(action, code) {
    state.lastRaw = null;
    state.rawResponseAvailable = false;
    state.lastAction = action.key;
    state.lastParams = {};
    renderViewModel({
        kind: "message",
        title: action.label || "当前任务",
        status: "未完成",
        message: "当前结果未能安全交接，尚未继续后续操作。请重新运行准备步骤。",
        user_error_code: code,
    });
    setStatus("交接未完成");
    updateRawDrawer();
}

function targetedContinuationContextIsCurrent(action, context, actions) {
    if (!action || !context || typeof context !== "object") return false;
    const screenKey = String(state.screen?.screen?.key || state.screen?.key || "");
    const source = currentAction(context.sourceActionKey);
    const panelKey = String(context.panelKey || "");
    const panel = typeof currentDashboardPanel === "function"
        ? currentDashboardPanel(panelKey)
        : null;
    const container = panel
        ? els.main.querySelector(`[data-dashboard-panel="${CSS.escape(panel.key)}"]`)
        : null;
    const hasDeclaredSourceRow = (state.screen?.screen?.dashboard_panels || [])
        .some(sourcePanel => (sourcePanel.row_actions || []).some(descriptor => (
            descriptor.action_key === source?.key
            && descriptor.result_panel_key === panelKey
            && !descriptor.refresh_panel_key
        )));
    const hasDeclaredSourceTask = (state.screen?.screen?.dashboard_panels || [])
        .some(sourcePanel => (
            sourcePanel.action_key === source?.key
            && (sourcePanel.result_panel_key || sourcePanel.key) === panelKey
            && !sourcePanel.refresh_panel_key
        ));
    if (!source || !panel || !container
        || screenKey !== String(context.screenKey || "")
        || screenKey !== String(action.screen_key || "")
        || String(source.screen_key || "") !== screenKey
        || (!hasDeclaredSourceRow && !hasDeclaredSourceTask)
        || container.dashboardResultActionKey !== String(context.panelActionKey || "")) {
        return false;
    }
    const incoming = context.kind === "readback"
        ? resultContinuations.incomingForReadback(actions || [], action.key)
        : resultContinuations.incomingForTarget(actions || [], action.key);
    return incoming.status === "ready"
        && incoming.sourceActionKey === String(context.sourceActionKey || "");
}

function appendTargetedContinuationAction(actionKey, context) {
    const action = currentAction(actionKey);
    const panel = typeof currentDashboardPanel === "function"
        ? currentDashboardPanel(context?.panelKey)
        : null;
    const container = panel
        ? els.main.querySelector(`[data-dashboard-panel="${CSS.escape(panel.key)}"]`)
        : null;
    const actions = Array.isArray(state.screen?.actions) ? state.screen.actions : [];
    if (!targetedContinuationContextIsCurrent(action, context, actions) || !container) {
        return false;
    }
    container.querySelector('[data-result-continuation="true"]')?.remove();
    const section = document.createElement("section");
    section.className = "tui-entry-actions";
    section.dataset.resultContinuation = "true";
    section.dataset.continuationPanelKey = String(context.panelKey);
    section.dataset.continuationActionKey = action.key;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = `继续：${action.label}`;
    button.addEventListener("click", () => {
        if (!targetedContinuationContextIsCurrent(action, context, state.screen?.actions || [])) {
            renderContinuationFailure(action, "tui_continuation_context_changed");
            return;
        }
        runAction(action.key, actionFormElement(action), {
            dashboardResultPanelKey: String(context.panelKey),
            dashboardContinuationContext: { ...context },
            continuationReadback: context.kind === "readback",
        });
    });
    section.appendChild(button);
    container.appendChild(section);
    return true;
}

function appendTargetedContinuationNextAction(targetActionKey, context) {
    return appendTargetedContinuationAction(targetActionKey, { ...context, kind: "target" });
}

function appendTargetedContinuationReadback(readbackActionKey, context) {
    return appendTargetedContinuationAction(readbackActionKey, { ...context, kind: "readback" });
}

function appendTargetedContinuationResult({
    action,
    panelKey,
    sourceActionKey,
    receivedContinuation,
    targetResultUnknown,
    unresolvedReadback,
    readbackActionKey,
}) {
    const resolvedSourceActionKey = receivedContinuation?.sourceActionKey
        || sourceActionKey
        || action.key;
    const context = {
        sourceActionKey: resolvedSourceActionKey,
        screenKey: String(action.screen_key || ""),
        panelKey,
        panelActionKey: action.key,
    };
    if (receivedContinuation) {
        appendTargetedContinuationNextAction(receivedContinuation.targetActionKey, context);
    } else if ((targetResultUnknown || unresolvedReadback) && readbackActionKey) {
        appendTargetedContinuationReadback(readbackActionKey, context);
    }
}

function renderTargetedContinuationAbort({ action, error, panelKey, context, params, readbackActionKey }) {
    const resultPanelKey = String(panelKey || "").trim();
    if (resultPanelKey && context) {
        renderDashboardActionError(resultPanelKey, error, action, params);
        appendTargetedContinuationReadback(readbackActionKey, {
            sourceActionKey: context.sourceActionKey,
            screenKey: String(action.screen_key || ""),
            panelKey: resultPanelKey,
            panelActionKey: action.key,
        });
        return;
    }
    offerContinuationReadback(readbackActionKey);
}

function renderTargetedContinuationFailure({
    action,
    error,
    panelKey,
    params,
    ambiguousTarget,
    sourceActionKey,
    readbackActionKey,
}) {
    renderDashboardActionError(panelKey, error, action, params);
    if (ambiguousTarget && readbackActionKey) {
        appendTargetedContinuationReadback(readbackActionKey, {
            sourceActionKey,
            screenKey: String(action.screen_key || ""),
            panelKey,
            panelActionKey: action.key,
        });
    }
}

function acceptActionContinuationResult(action, actions, result, requestToken, idempotencyKey, submittedScope) {
    const acceptResultArgs = [
        action,
        actions,
        result,
        Date.now(),
        requestToken,
        idempotencyKey,
    ];
    if (submittedScope !== undefined) acceptResultArgs.push(submittedScope);
    const accepted = resultContinuations.acceptResult(...acceptResultArgs);
    if (accepted.status === "stored") {
        delete result.continuation;
        return { result, receivedContinuation: accepted, invalid: false };
    }
    if (!["unexpected", "invalid", "missing", "expired", "leaked"].includes(accepted.status)) {
        return { result, receivedContinuation: null, invalid: false };
    }
    return {
        result: {
            outcome: "failed",
            error_code: `tui_result_continuation_${accepted.status}`,
            response: { status_code: 502 },
            view_model: {
                kind: "message",
                title: action.label || "当前任务",
                status: "未完成",
                message: "当前结果未能安全交接，尚未继续后续操作。请重新运行准备步骤。",
                user_error_code: `tui_result_continuation_${accepted.status}`,
            },
            debug: { raw_available: false, raw_response: null },
        },
        receivedContinuation: null,
        invalid: true,
    };
}

function classifyContinuationActionResponse({
    action,
    actions,
    result,
    actualActionKey,
    continuationTarget,
    requestConfirmed,
    continuationReusesSourceKey,
    readbackActionKey,
    continuationReadback,
    readbackResolved,
    confirmedMutation,
}) {
    const reportedStatus = Number(result.response?.status_code ?? result.status_code ?? 0);
    if ([401, 403].includes(reportedStatus)
        && String(action.key).startsWith("simulated-trading.fee-correction-")) {
        resultContinuations.clearScreen(action.screen_key);
    }
    const reportedOutcome = String(result.outcome || "").trim().toLowerCase();
    const targetResultUnknown = continuationTarget
        && requestConfirmed
        && continuationReusesSourceKey
        && Boolean(readbackActionKey)
        && Number.isFinite(reportedStatus)
        && (reportedStatus >= 500 || reportedOutcome === "partial");
    const brokerImportNeedsRepreview = continuationTarget
        && actualActionKey === "audit.manual-trade-import"
        && reportedStatus === 409;
    const unresolvedReadback = continuationReadback && !readbackResolved;
    const reportedOwnerFailure = (Number.isFinite(reportedStatus) && reportedStatus >= 400)
        || ["failed", "blocked"].includes(reportedOutcome)
        || targetResultUnknown
        || unresolvedReadback
        || isDashboardScopeInvalid(result);
    const reportedServerFailure = (Number.isFinite(reportedStatus) && reportedStatus >= 500)
        || ["failed", "blocked"].includes(reportedOutcome);
    const reportedResultFeedback = targetResultUnknown || unresolvedReadback
        ? "原请求仍待确认；没有匹配回执时请勿重复提交"
        : reportedOwnerFailure
            ? (reportedOutcome === "blocked"
                ? "结果受阻，未形成可用结果"
                : (confirmedMutation
                    ? "操作未完成，请检查结果后重试"
                    : "读取失败，请检查结果后重试"))
            : "";
    if (targetResultUnknown) {
        resultContinuations.markTargetUnknown(action, actions);
    }
    if (continuationTarget && (!reportedServerFailure || brokerImportNeedsRepreview)
        && !targetResultUnknown) {
        resultContinuations.clearTargetRequest(action);
        if (brokerImportNeedsRepreview) {
            resultContinuations.clearScreen(action.screen_key);
        }
    }
    return {
        reportedStatus,
        reportedOutcome,
        targetResultUnknown,
        brokerImportNeedsRepreview,
        unresolvedReadback,
        reportedOwnerFailure,
        reportedServerFailure,
        confirmedMutation,
        reportedResultFeedback,
    };
}

function appendContinuationNextAction(targetActionKey) {
    const targetAction = currentAction(targetActionKey);
    if (!targetAction) {
        return;
    }
    const section = document.createElement("section");
    section.className = "tui-entry-actions";
    section.dataset.resultContinuation = "true";
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = `继续：${targetAction.label}`;
    button.addEventListener("click", () => {
        runAction(targetAction.key, actionFormElement(targetAction));
    });
    section.appendChild(button);
    els.main.appendChild(section);
}

function slowActionRetryOptions(action) {
    const incomingContinuation = resultContinuations.incomingForTarget(
        state.screen?.actions || [],
        action.key,
    );
    if (incomingContinuation.status === "ready") {
        return { continuationRetry: true };
    }
    return {
        params: { ...state.lastParams },
        idempotencyKey: state.lastIdempotencyKey,
    };
}

function offerActionRetry(actionKey, params, options = {}) {
    const action = currentAction(actionKey);
    const retryParams = passiveReadRetryParams(action, params);
    if (action) {
        appendPassiveReadEntry(action, params || {});
    }
    if (retryParams) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "tui-action-submit";
        button.dataset.actionReadRetry = "true";
        button.textContent = "重新读取";
        button.addEventListener("click", () => {
            button.disabled = true;
            runAction(actionKey, null, { params: { ...retryParams }, readRetry: true });
        });
        els.main.appendChild(button);
        return;
    }
    if (!options.idempotencyKey || !params) return;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "tui-action-submit";
    button.dataset.actionSubmissionRetry = "true";
    button.textContent = "重试本次提交";
    button.addEventListener("click", () => {
        button.disabled = true;
        runAction(actionKey, null, { ...options, params: { ...params } });
    });
    els.main.appendChild(button);
}

function offerContinuationRetry(actionKey) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "tui-action-submit";
    button.dataset.actionSubmissionRetry = "true";
    button.textContent = "重试本次提交";
    button.addEventListener("click", () => {
        button.disabled = true;
        runAction(actionKey, null, { continuationRetry: true });
    });
    els.main.appendChild(button);
}

function offerContinuationReadback(actionKey) {
    if (actionKey === "simulated-trading.order-by-key") {
        const targetActionKey = "simulated-trading.order-confirm";
        showUnknownContinuation(currentAction(targetActionKey), targetActionKey);
        return;
    }
    if (actionKey === "rebalance-plan.order-by-key") {
        const targetActionKey = "rebalance-plan.order-confirm";
        showUnknownContinuation(currentAction(targetActionKey), targetActionKey);
        return;
    }
    const button = document.createElement("button");
    button.type = "button";
    button.className = "tui-action-submit";
    button.dataset.continuationReadback = "true";
    button.textContent = "查询原请求结果";
    button.addEventListener("click", () => {
        button.disabled = true;
        runAction(actionKey, null, { continuationReadback: true });
    });
    els.main.appendChild(button);
}

function showUnknownContinuation(action, targetActionKey) {
    const actions = Array.isArray(state.screen?.actions) ? state.screen.actions : [];
    const sourceDescriptor = resultContinuations.incomingForTarget(actions, targetActionKey);
    const planOrderRecovery = sourceDescriptor.sourceActionKey === "rebalance-plan.preview-order";
    const ownerOrderRecovery = planOrderRecovery
        || sourceDescriptor.sourceActionKey === "simulated-trading.order-preview";
    const readbackLabel = planOrderRecovery
        ? "核对同一计划订单"
        : ownerOrderRecovery ? "核对同一原订单" : "查询原请求结果";
    const readbackAction = currentAction(
        sourceDescriptor.status === "ready" ? sourceDescriptor.readbackActionKey : "",
    );
    els.main.innerHTML = `
        <section class="tui-entry-state" role="alert">
            <div class="tui-view-status">原请求结果待确认</div>
            <div class="tui-entry-copy">
                <strong>${ownerOrderRecovery
                    ? planOrderRecovery
                        ? "上一笔计划订单确认结果尚未确认。请先核对同一计划订单。"
                        : "上一笔模拟订单确认结果尚未确认。请先查询同一原订单。"
                    : "上一笔更正请求结果尚未确认。请先查询原请求。"}</strong>
                <p>${ownerOrderRecovery
                    ? "只读核对不会重新获取行情或创建新订单；未找到订单时仍属于待核对状态。"
                    : "查询会沿用原请求身份；没有匹配回执时仍保持待确认。"}</p>
            </div>
            <div class="tui-entry-actions">
                ${readbackAction ? `<button type="button" data-continuation-readback>${readbackLabel}</button>` : ''}
            </div>
        </section>
    `;
    els.main.querySelector("[data-continuation-readback]")?.addEventListener("click", () => {
        runAction(readbackAction.key, null, { continuationReadback: true });
    });
    setStatus("原请求结果待确认");
}

function continuationFailureState({
    target,
    confirmed,
    reuseSourceKey,
    readbackActionKey,
    error,
    fetchStarted,
    fetchReturned,
}) {
    if (!target) return { retryable: false, unknown: false };
    const status = Number(error?.status);
    const explicitClientRejection = status >= 400 && status < 500;
    const retryable = !explicitClientRejection
        && (status >= 500 || (fetchStarted && !fetchReturned));
    return {
        retryable,
        unknown: Boolean(confirmed && reuseSourceKey && readbackActionKey && retryable),
    };
}

function clearContinuationSourceTriggerGuard(sourceActionKey, completed) {
    if (!completed) return false;
    const lastTriggeredAction = currentAction(state.lastFormTriggerRef);
    if (lastTriggeredAction?.key !== sourceActionKey) return false;
    state.lastFormTriggerRef = "";
    state.lastFormTriggerForm = null;
    state.lastFormTriggerAt = 0;
    return true;
}

function handleFeeScopeChange(form, event) {
    if (!["account_id", "trade_id"].includes(event.target?.name)) return;
    const action = currentAction(actionRefFromForm(form));
    if (!String(action?.key || "").startsWith("simulated-trading.fee-correction-")) return;
    const scope = Object.fromEntries(["account_id", "trade_id"].map(key =>
        [key, formFieldElement(form, key)?.value || ""]));
    if (!resultContinuations.setActiveScope(action, state.screen?.actions || [], scope)) return;
    // Invalidate the old request generation before clearing its visible facts.
    startPendingRequest(new AbortController());
    clearPendingRequest();
    closeModal();
    state.currentViewModel = null;
    state.currentRows = [];
    state.visibleRows = [];
    state.selectedRowContext = null;
    state.lastParams = {};
    state.lastAction = null;
    state.lastRaw = null;
    state.rawResponseAvailable = false;
    renderError("账户或成交已变化，请重新读取费用材料；原未决结果并未因此撤销。");
    renderInspector({ title: "请重新读取费用材料", rows: [], body: "切换范围不代表原请求未发生。" });
    updateRawDrawer();
}

function isOwnerOrderMutationAction(actionKey) {
    return [
        'simulated-trading.order-match',
        'simulated-trading.order-decision-apply',
        'simulated-trading.order-cancel',
    ].includes(String(actionKey || ''));
}

function isOwnerOrderMatchAction(actionKey) {
    return String(actionKey || '') === 'simulated-trading.order-match';
}

function ownerOrderOperationScopeFields(action) {
    if (!Array.isArray(action?.fields)) return [];
    const actionKey = String(action?.key || '');
    return action.fields.filter(field => field?.binding === 'path'
        || (isOwnerOrderMatchAction(actionKey)
            && field?.binding === 'body'
            && field?.key === 'session_date'));
}

function beginOwnerOrderMutationRequest(action, requestId, options, form) {
    state.pendingOrderMutation = null;
    if (!isOwnerOrderMutationAction(action?.key)) return false;
    const params = options.params && typeof options.params === 'object'
        ? { ...options.params }
        : {};
    if (form) {
        ownerOrderOperationScopeFields(action).forEach(field => {
            const control = formFieldElement(form, field.key);
            if (control) params[field.key] = control.value;
        });
    }
    state.pendingOrderMutation = {
        requestId,
        actionKey: String(action.key),
        confirmed: Boolean(options.confirmed),
        fetchStarted: false,
        params,
    };
    return true;
}

function rememberOwnerOrderMutationParams(requestId, params) {
    if (state.pendingOrderMutation?.requestId === requestId) {
        state.pendingOrderMutation.params = { ...params };
    }
}

function markOwnerOrderMutationDispatched(requestId, confirmed) {
    if (state.pendingOrderMutation?.requestId === requestId) {
        state.pendingOrderMutation.fetchStarted = true;
        state.pendingOrderMutation.confirmed = confirmed;
    }
}

function clearOwnerOrderMutationRequest(requestId) {
    if (state.pendingOrderMutation?.requestId === requestId) {
        state.pendingOrderMutation = null;
    }
}

function handleOwnerOrderMutationFailure(actionKey, requestId, request) {
    clearOwnerOrderMutationRequest(requestId);
    return handleUnknownOwnerOrderMutationOutcome(actionKey, request);
}

function handleUnknownOwnerOrderMutationOutcome(actionKey, request) {
    if (!isOwnerOrderMutationAction(actionKey)
        || !request.confirmed
        || !request.fetchStarted
        || !(request.error?.name === 'AbortError'
            || Number(request.error?.status || 0) >= 500
            || !request.fetchReturned)) {
        return false;
    }
    clearPendingRequest();
    renderUnknownOrderMutationOutcome(actionKey, request.params || {});
    return true;
}

function renderUnknownOrderMutationOutcome(actionKey, params) {
    const publicId = (value) => {
        if (typeof value === 'number' && Number.isSafeInteger(value) && value > 0) {
            return String(value);
        }
        if (typeof value === 'string' && /^[1-9][0-9]*$/.test(value)) {
            return value;
        }
        return null;
    };
    const accountId = publicId(params?.account_id);
    const orderId = publicId(params?.order_id);
    const decisionId = publicId(params?.decision_id);
    const sessionDate = typeof params?.session_date === 'string'
        && /^\d{4}-\d{2}-\d{2}$/.test(params.session_date)
        ? params.session_date
        : null;
    const isApply = actionKey === 'simulated-trading.order-decision-apply';
    const isMatch = isOwnerOrderMatchAction(actionKey);
    const nextSteps = [];
    if (accountId && orderId) {
        if (isMatch) {
            nextSteps.push({
                label: sessionDate
                    ? `读取原账户 ${accountId}、订单 ${orderId} 的撮合决定历史（核对交易日 ${sessionDate}）`
                    : `读取原账户 ${accountId}、订单 ${orderId} 的撮合决定历史`,
                action_key: 'simulated-trading.order-decisions',
                params: { account_id: accountId, order_id: orderId, limit: 5 },
            });
        } else {
            if (isApply && decisionId) {
                nextSteps.push({
                    label: `读取原账户 ${accountId}、订单 ${orderId} 的撮合决定列表（含决定 ${decisionId}）`,
                    action_key: 'simulated-trading.order-decisions',
                    params: { account_id: accountId, order_id: orderId, limit: 5 },
                });
            } else if (!isApply) {
                nextSteps.push({
                    label: `重新读取原账户 ${accountId} 的订单列表（定位订单 ${orderId}）`,
                    action_key: 'simulated-trading.orders',
                    params: { account_id: accountId, limit: 5 },
                });
            }
            nextSteps.push({
                label: `查看原账户 ${accountId}、订单 ${orderId} 的成交回执`,
                action_key: 'simulated-trading.order-fills',
                params: { account_id: accountId, order_id: orderId, limit: 5 },
            });
        }
    }
    const title = isMatch
        ? '原日线撮合请求结果暂不能确认'
        : isApply ? '原撮合决定入账状态暂不能确认' : '原订单撤销状态暂不能确认';
    const status = isMatch
        ? '撮合决定状态尚未确认'
        : isApply ? '入账结果尚未确认' : '撤销结果尚未确认';
    let summary;
    if (isMatch) {
        summary = nextSteps.length
            ? `账户 ${accountId}、订单 ${orderId}、交易日 ${sessionDate || '未知'} 的撮合请求结果暂不能确认。请先读取原订单决定历史；核对后如仍需处理，请在同一账户、订单和交易日显式重试。不会自动重新撮合或入账。`
            : '撮合请求结果暂不能确认，且原订单范围无法核对。请先重新选择本人账户并读取订单记录。';
    } else if (isApply) {
        summary = nextSteps.length
            ? `账户 ${accountId}、订单 ${orderId}、决定 ${decisionId} 的请求结果暂不能确认。请先读取原决定列表和成交回执；如仍无法确认，可从原决定页对同一决定显式重试，已有入账会按原结果核对，不要重新撮合。`
            : '请求结果暂不能确认，且原订单范围无法核对。请先重新选择本人账户并读取订单记录。';
    } else {
        summary = nextSteps.length
            ? `账户 ${accountId}、订单 ${orderId} 的撤销结果暂不能确认。请先读取原订单状态和成交回执，再决定是否从原订单页重试。`
            : '撤销结果暂不能确认，且原订单范围无法核对。请先重新选择本人账户并读取订单记录。';
    }
    state.currentViewModel = null;
    state.currentRows = [];
    state.visibleRows = [];
    state.selectedRowContext = null;
    state.lastParams = {};
    state.lastAction = null;
    state.lastPager = null;
    state.lastIdempotencyKey = null;
    state.lastRaw = null;
    state.rawResponseAvailable = false;
    renderViewModel({
        kind: 'detail',
        title,
        status,
        outcome: 'blocked',
        business_summary: summary,
        fields: [],
        nested: [],
        sections: [],
        next_steps: nextSteps,
    });
    setStatus(title);
}

function ownerOrderConfirmationContextIsCurrent(context) {
    if (!isOwnerOrderMutationAction(context.actionKey)) return true;
    const currentScreenKey = String(state.screen?.screen?.key || state.screen?.key || '');
    if (state.latestRequestId !== context.requestId
        || currentScreenKey !== context.screenKey
        || state.lastAction !== context.lastAction) {
        return false;
    }
    const currentActions = Array.isArray(state.screen?.actions) ? state.screen.actions : [];
    if (context.screenKey && !currentActions.some(item => item?.key === context.actionKey)) {
        return false;
    }
    if (context.lastAction !== context.actionKey) return true;
    const currentParams = state.lastParams && typeof state.lastParams === 'object'
        ? state.lastParams
        : {};
    const scopeFields = ownerOrderOperationScopeFields(context.action)
        .filter(field => typeof field.key === 'string');
    const scope = Object.fromEntries(
        scopeFields
            .filter(field => Object.prototype.hasOwnProperty.call(context.params || {}, field.key))
            .map(field => [field.key, String(context.params[field.key] ?? '')]),
    );
    return Object.entries(scope).every(([key, value]) =>
        String(currentParams[key] ?? '') === value);
}

function handleOrderOperationScopeChange(form, event) {
    if (!['input', 'change'].includes(event?.type)) return;
    const action = currentAction(actionRefFromForm(form));
    const actionKey = String(action?.key || '');
    if (!isOwnerOrderMutationAction(actionKey)) return;
    const scopeFields = ownerOrderOperationScopeFields(action)
        .filter(field => typeof field.key === 'string');
    if (!scopeFields.some(field => field.key === event.target?.name)) return;

    const pending = state.pendingOrderMutation?.actionKey === actionKey
        ? state.pendingOrderMutation
        : null;
    const baseline = pending?.params
        || (state.lastAction === actionKey ? state.lastParams : null);
    if (!baseline) return;
    const hasScopeChange = scopeFields.some(field => {
        const control = formFieldElement(form, field.key);
        const currentValue = String(control?.value ?? '');
        return currentValue !== String(baseline[field.key] ?? '');
    });
    if (!hasScopeChange) return;

    const originalParams = { ...baseline };
    const uncertain = Boolean(pending?.confirmed && pending.fetchStarted);
    const confirmationWasOpen = Boolean(els.modal && !els.modal.hidden);
    state.pendingOrderMutation = null;
    startPendingRequest(new AbortController());
    clearPendingRequest();
    closeModal();
    state.currentViewModel = null;
    state.currentRows = [];
    state.visibleRows = [];
    state.selectedRowContext = null;
    state.selectedRowIndex = 0;
    state.lastAction = null;
    state.lastParams = {};
    state.lastPager = null;
    state.lastIdempotencyKey = null;
    state.lastRaw = null;
    state.rawResponseAvailable = false;
    if (uncertain) {
        renderUnknownOrderMutationOutcome(actionKey, originalParams);
        renderInspector({
            title: '原订单操作结果暂不能确认',
            rows: [],
            body: '已清除旧范围结果；下面的回读入口仍固定指向原账户和订单。',
        });
    } else {
        const accountId = String(originalParams.account_id ?? '');
        const orderId = String(originalParams.order_id ?? '');
        const targetSuffix = actionKey === 'simulated-trading.order-decision-apply'
            ? `、决定 ${String(originalParams.decision_id ?? '')}`
            : isOwnerOrderMatchAction(actionKey)
                ? `、交易日 ${String(originalParams.session_date ?? '')}`
                : '';
        const message = confirmationWasOpen
            ? `账户 ${accountId}、订单 ${orderId}${targetSuffix} 的确认已因表单目标变化关闭。请重新读取原范围后再确认。`
            : `账户 ${accountId}、订单 ${orderId}${targetSuffix} 的旧结果已清除。请按当前表单范围重新读取。`;
        renderError(message);
        renderInspector({ title: '订单操作范围已变化', rows: [], body: message });
    }
    updateRawDrawer();
}

function offerFeeFencedResolution(action, actions, result) {
    if (action.key !== "simulated-trading.fee-correction-discover") return;
    const offered = resultContinuations.offerFencedResolution(action, actions, result);
    if (offered.status !== "ready") return;
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.feeEndFenced = "true";
    button.textContent = "结束这份旧材料的确认，继续核对或准备新材料";
    button.addEventListener("click", () => {
        showModal("结束旧材料确认", `
            <p>材料 ${escapeHtml(offered.proof.source_locator)} 的旧确认已受较新账户策略隔离。</p>
            <p>本操作仅结束这份旧材料在当前页面的确认流程；历史是否入账仍须核对回执。
            不会删除账务事件、修改策略或自动准备新材料。</p>
            <button type="button" data-fee-ack-fenced>明确结束旧确认</button>`);
        els.modalBody.querySelector("[data-fee-ack-fenced]")?.addEventListener("click", () => {
            const ended = resultContinuations.endFencedConfirmation(action, actions, { confirmed: true });
            closeModal();
            if (ended.status !== "ended") {
                setStatus("材料范围已变化，请重新读取原材料状态");
                return;
            }
            const scope = { account_id: ended.proof.account_id, trade_id: ended.proof.trade_id };
            renderViewModel({ kind: "message", title: "旧材料确认已结束", status: "历史入账状态仍待核对",
                outcome: "noop", business_summary: "仅结束旧确认；不能据此认定历史未入账。",
                message: "没有自动发起新材料或入账操作。请核对原回执，或重新准备并确认新材料。",
                blocking_reason: "新材料仍由账户全部材料状态和当前策略核对决定。",
                next_steps: [
                    { label: "核对原材料回执", action_key: "simulated-trading.fee-correction-recover",
                        params: { ...scope, source_locator: ended.proof.source_locator } },
                    { label: "准备新的材料预览", action_key: "simulated-trading.fee-correction-preview", params: scope },
                ] });
            renderInspector({ title: "旧确认已结束，历史仍待核对", rows: [],
                body: "较新策略使旧确认失效，不代表历史从未入账。" });
        });
    });
    els.main.appendChild(button);
}

    function dashboardPanelMarkup(panelKey) {
        const panel = currentDashboardPanel(panelKey);
        const container = panel
            ? els.main.querySelector(`[data-dashboard-panel="${CSS.escape(panel.key)}"]`)
            : null;
        return sourcePanelMarkup(container);
    }

    function restoreDashboardActionPanel(options = {}) {
        const panelKey = String(options.dashboardResultPanelKey || "").trim();
        if (!panelKey || !Object.prototype.hasOwnProperty.call(options, "dashboardResultPanelMarkup")) {
            return;
        }
        const panel = currentDashboardPanel(panelKey);
        const container = panel
            ? els.main.querySelector(`[data-dashboard-panel="${CSS.escape(panel.key)}"]`)
            : null;
        if (!panel || !container) {
            return;
        }
        container.innerHTML = options.dashboardResultPanelMarkup;
        // HTML snapshots retain binding markers, but their DOM listeners are gone.
        for (const marker of ["data-copy-bound", "data-secret-bound", "data-row-action-bound", "data-dashboard-open-bound"]) {
            container.querySelectorAll(`[${marker}]`).forEach(node => node.removeAttribute(marker));
        }
        bindCopyButtons(container);
        bindDashboardRowActions(container, panel);
        bindDashboardPanelOpenControls(container);
        processHostSlot(container);
    }

    function renderDashboardActionLoading(panelKey, action) {
        const panel = currentDashboardPanel(panelKey);
        const container = panel
            ? els.main.querySelector(`[data-dashboard-panel="${CSS.escape(panel.key)}"]`)
            : null;
        if (!panel || !container) {
            return;
        }
        container.panelViewModel = null;
        container.innerHTML = renderDashboardPanelShell(
            panel,
            `<div class="tui-loading">正在执行${escapeHtml(action.label || "当前操作")}...</div>`,
        );
    }
