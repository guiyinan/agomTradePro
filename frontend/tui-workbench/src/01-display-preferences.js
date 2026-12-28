    // Language follows the device's current offset until the user chooses one.
    // The display zone is independent of language and of all business dates.
    const displayStorageKey = "agom-tui-display:v1";
    const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    const displayZones = new Set([
        "UTC", "Asia/Shanghai", localZone,
        ...(Intl.supportedValuesOf?.("timeZone") || ["America/New_York", "Europe/London", "Asia/Tokyo"]),
    ]);
    let languageChoice = "auto";
    let zoneChoice = "auto";
    let clockFormatter;
    let offsetFormatter;
    let lastRefreshAt = null;

    function updateClock() {
        const now = new Date();
        if (els.clock) els.clock.textContent = clockFormatter.format(now);
        if (els.zoneOffset) {
            const offset = offsetFormatter.formatToParts(now).find(part => part.type === "timeZoneName").value;
            const label = offset === "GMT" ? "UTC+00:00" : offset.replace("GMT", "UTC");
            if (els.zoneOffset.textContent !== label) els.zoneOffset.textContent = label;
        }
    }

    function applyDisplayPreferences(language, zone, persist = true) {
        languageChoice = ["zh-CN", "en"].includes(language) ? language : "auto";
        zoneChoice = displayZones.has(zone) ? zone : "auto";
        const timeZone = zoneChoice === "auto" ? localZone : zoneChoice;
        const locale = languageChoice === "auto"
            ? (new Date().getTimezoneOffset() === -480 ? "zh-CN" : "en")
            : languageChoice;
        clockFormatter = new Intl.DateTimeFormat("sv-SE", {
            timeZone, year: "numeric", month: "2-digit", day: "2-digit",
            hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
        });
        offsetFormatter = new Intl.DateTimeFormat("en-US", { timeZone, timeZoneName: "longOffset" });
        updateClock();
        if (lastRefreshAt) els.lastRefresh.textContent = clockFormatter.format(lastRefreshAt);
        if (els.languageLabel) {
            els.languageLabel.lang = locale === "en" ? "zh-CN" : "en";
            els.languageLabel.textContent = locale === "en" ? "中文" : "English";
            els.languageToggle.title = locale === "en" ? "Switch to Chinese (Shift+F2)" : "切换到英文 (Shift+F2)";
        }
        applyWorkbenchLanguage(locale);
        if (persist) {
            safeStorageSet("localStorage", userStorageKey(displayStorageKey),
                JSON.stringify({ language: languageChoice, zone: zoneChoice }));
        }
    }

    function toggleLanguage() {
        applyDisplayPreferences(document.documentElement.lang === "en" ? "zh-CN" : "en", zoneChoice);
    }

    function showDisplaySettings() {
        showModal("语言和时区", `
            <form class="tui-display-form" data-display-form>
                <label class="tui-field">
                    <span>界面语言</span>
                    <select data-language-select>
                        <option value="auto">自动（本地 UTC+8 使用中文，其他时区使用英文）</option>
                        <option value="zh-CN" lang="zh-CN" translate="no">简体中文</option>
                        <option value="en" lang="en" translate="no">English</option>
                    </select>
                </label>
                <label class="tui-field">
                    <span>工作台时区</span>
                    <select data-time-zone></select>
                </label>
                <p>仅调整工作台时钟和最近接收时间。行情时间和交易日期保持原样。</p>
                <div class="tui-display-actions">
                    <button type="button" class="tui-confirm-button" data-cancel-display>取消</button>
                    <button type="submit" class="tui-confirm-button" data-apply-display>应用</button>
                </div>
            </form>
        `, { className: "is-display-settings" });
        const form = els.modalBody.querySelector("[data-display-form]");
        const language = form.querySelector("[data-language-select]");
        const zone = form.querySelector("[data-time-zone]");
        language.value = languageChoice;
        zone.add(new Option(`跟随设备 (${localZone})`, "auto"));
        for (const name of displayZones) zone.add(new Option(name, name));
        zone.value = zoneChoice;
        form.querySelector("[data-cancel-display]").addEventListener("click", () => closeModal());
        form.addEventListener("submit", event => {
            event.preventDefault();
            closeModal();
            applyDisplayPreferences(language.value, zone.value);
        });
        language.focus();
    }

    function initializeDisplayPreferences() {
        let preferences;
        try {
            preferences = JSON.parse(safeStorageGet("localStorage", userStorageKey(displayStorageKey), "null"));
        } catch {
            // A damaged local preference should not prevent startup.
        }
        applyDisplayPreferences(preferences?.language, preferences?.zone, false);
        els.languageToggle?.addEventListener("click", toggleLanguage);
        els.displaySettings?.addEventListener("click", showDisplaySettings);
    }
