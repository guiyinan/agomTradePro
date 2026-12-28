    // Only translate presentation copy. Keys, values, permissions and the
    // original view model remain in the source language for all commands.
    const uiTextHosts = [
        ".tui-menubar", ".tui-system-strip", ".tui-status-strip", ".tui-function-bar",
        ".tui-titlebar", ".tui-panel-title", ".tui-help-grid", ".tui-display-form",
        "[data-module-tree]", "[data-actions-panel]", "[data-workflow-strip]",
        "[data-task-home]", "[data-task-home-placeholder]", ".tui-home-actions",
        ".tui-inspector-title", ".tui-inspector-summary", ".tui-inspector-sections",
        ".tui-decision-cue", ".tui-view-status", ".tui-panel-caption", ".tui-panel-heading-tools",
        ".tui-panel-note", ".tui-panel-placeholder", ".tui-panel-error", ".tui-status-hero",
        ".tui-application-error", ".tui-dashboard-action-prompt", ".tui-filter-strip",
        ".tui-loading", ".tui-empty-state", ".tui-error", ".tui-datagrid-pager",
        ".tui-entry-grid", ".tui-entry-copy", ".tui-copy-head", ".tui-action-form", ".tui-confirmation",
        ".tui-missing-fields", ".tui-nested-list", ".tui-field", ".tui-message-section h4",
        "[data-ui-label]", "button", "label", "summary", "a", "dt", "th", "h2", "h3", "h4",
    ].join(",");
    const untranslated = [
        '[translate="no"]', "pre", "code", "svg", "[contenteditable]", "[data-raw-panel]",
        "[data-secret-value]", 'select[data-options-lookup] option:not([value=""])',
        "td:not(.tui-row-actions-cell, [data-ui-label])", "dd:not([data-ui-label])",
    ].join(",");
    const translatedAttributes = ["aria-label", "title", "placeholder"];
    const originalCopy = new WeakMap();
    let languageObserver;

    function message(text) {
        return Object.hasOwn(englishMessages, text) ? englishMessages[text] : text;
    }

    function englishUiText(value) {
        const text = String(value ?? "").trim();
        if (!/[\u3400-\u9fff]/.test(text)) return text;
        if (englishMessages[text]) return englishMessages[text];
        const normalized = text.replace(/\s+/g, " ");
        if (englishMessages[normalized]) return englishMessages[normalized];
        // Dynamic workbench messages. Substitute only known UI fragments,
        // never translate arbitrary substrings of a name or a result.
        const patterns = [
            [/^跟随设备 (.+)$/, "Device time zone $1"],
            [/^查看“(.+)”的当前结果。$/, (_, label) => `View current results for ${message(label)}.`],
            [/^按所需条件查看“(.+)”。$/, (_, label) => `Filter results for ${message(label)}.`],
            [/^执行“(.+)”操作；提交前需确认。$/, (_, label) => `Run ${message(label)}. Confirmation required.`],
            [/^通过“(.+)”完成 AI 交互；提交前需确认。$/, (_, label) => `Use ${message(label)} to interact with AI. Confirmation required.`],
            [/^输入(.+)$/, (_, field) => `Enter ${message(field.trim())}`],
            [/^(\d+) (.+)$/, (_, index, label) => `${index} ${message(label)}`],
            [/^([<>]) (.+)$/, (_, arrow, label) => `${arrow} ${message(label)}`],
            [/^(.+) >$/, (_, label) => `${message(label)} >`],
            [/^(收藏工作区|取消收藏工作区|返回原任务|继续)：(.+)$/, (_, verb, label) => `${message(verb)}: ${message(label)}`],
            [/^(主题已切换|当前主题): (.+)$/, (_, name, style) => `${message(name)}: ${style}`],
            [/^本次已操作 (\d+\/\d+) \/ 操作 (\d+) \/ 支撑 (\d+) \/ 高级 (\d+)(?: \/ 匹配 (\d+))?$/,
                (_, done, actions, support, advanced, matches) =>
                    `Run ${done} / Actions ${actions} / Checks ${support} / Advanced ${advanced}${matches ? " / Matches " + matches : ""}`],
            [/^更多任务（(\d+)）$/, "More tasks ($1)"],
            [/^已从选中行填充 (\d+) 项$/, "Filled $1 fields from the selected row"],
            [/^已定位到 (.+)$/, (_, label) => `Selected ${message(label)}`],
            [/^任务模式当前显示(.+)；切换专业模式后可(.+)$/, (_, label, verb) =>
                `${message(label)} is open. Switch to Professional to ${message(verb)}.`],
            [/^说明栏宽度 (\d+px)$/, "Inspector width $1"],
            [/^追踪编号：(.+)$/, "Trace ID: $1"],
            [/^请填写“(.+)”后继续$/, (_, name) => `Complete “${message(name)}” to continue`],
            [/^已定位“(.+)”，请核对对象后继续$/, (_, name) => `Selected “${message(name)}”. Check the target before continuing.`],
            [/^下一项需要参数: (.+)$/, (_, fields) => `Required fields: ${fields.split(", ").map(message).join(", ")}`],
            [/^正在读取第 (\d+) 页，当前仍显示第 (\d+) 页。$/, "Loading page $1. Page $2 is still visible."],
            [/^重试第 (\d+) 页$/, "Retry page $1"],
            [/^第 (\d+) 行$/, "Row $1"],
            [/^已导出 (\d+) 行$/, "Exported $1 rows"],
            [/^第 (\d+(?: \/ \d+)?) 页$/, "Page $1"],
            [/^\/ (\d+) 页$/, "/ $1"],
            [/^第 (\d+–\d+) 条，共 (\d+) 行$/, "Rows $1 of $2"],
            [/^本批 (\d+) 条，总量未知$/, "$1 rows in this batch, total unknown"],
            [/^当前页 (\d+) 条$/, "$1 rows on this page"],
            [/^共 (\d+) 条$/, "$1 total"],
            [/^实际展示 (\d+) 条$/, "Showing $1 rows"],
            [/^已加载 (\d+) 条$/, "$1 loaded"],
            [/^显示前 (\d+) 条，共 (\d+) 条$/, "First $1 of $2 rows"],
            [/^显示前 (\d+) 条$/, "First $1 rows"],
            [/^(显示|隐藏|复制|返回|展开|打开)(.+)$/, (_, verb, label) => `${message(verb)} ${message(label)}`],
            [/^其余 (\d+) 项$/, "$1 more items"],
            [/^页 (\S+) \| (\d+) 行 \| (.+)$/, "Page $1 | $2 rows | $3"],
            [/^(选中记录|行|筛选) (\d+\/\d+)$/, (_, name, count) => `${message(name)} ${count}`],
            [/^表格 (\d+\/\d+) 行$/, "Table · $1 rows"],
            [/^筛选后 (\d+\/\d+) 行$/, "Filtered · $1 rows"],
            [/^详情 (\d+) 项$/, "Details · $1 fields"],
            [/^(.+)每页条数$/, (_, name) => `${message(name)} rows per page`],
            [/^(.+)已复制$/, (_, label) => `Copied ${message(label)}`],
            [/^(.+)复制失败$/, (_, label) => `Could not copy ${message(label)}`],
        ];
        for (const [pattern, replacement] of patterns) {
            if (pattern.test(text)) return text.replace(pattern, replacement);
        }
        if (text.includes(" / ")) return text.split(" / ").map(englishUiText).join(" / ");
        if (text.includes(": ")) return text.split(": ").map(message).join(": ");
        return text.replace(/^(\d+) 项参数$/, "$1 parameters").replace(/^(\d+) 项$/, "$1 items");
    }

    // A text or attribute node keeps its own original, so identical English
    // translations can be reversed without guessing or rebuilding a form.
    function sourceCopy(node) {
        const saved = originalCopy.get(node);
        return saved && saved.translated === node.nodeValue ? saved.source : node.nodeValue;
    }

    function localizeCopy(node, english, override) {
        const source = sourceCopy(node);
        const value = source.trim();
        if (!value) return;
        const translated = english ? override || englishUiText(value) : value;
        const next = translated === value ? source : source.replace(value, () => translated);
        if (node.nodeValue !== next) node.nodeValue = next;
        if (next === source) originalCopy.delete(node);
        else originalCopy.set(node, { source, translated: next });
    }

    function localizeElement(element, english) {
        if (element.closest(untranslated)) return;
        for (const name of translatedAttributes) {
            const attribute = element.getAttributeNode(name);
            if (attribute) localizeCopy(attribute, english, element.dataset.rowActionEnglish);
        }
        if (element.matches("textarea, input, select, option:not([value])")) return;
        if (!element.closest(uiTextHosts)) return;
        for (const node of element.childNodes) {
            if (node.nodeType === Node.TEXT_NODE) localizeCopy(node, english);
        }
    }

    function localizeSubtree(root, english) {
        if (root.nodeType !== Node.ELEMENT_NODE) {
            if (root.parentElement) localizeElement(root.parentElement, english);
            return;
        }
        localizeElement(root, english);
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT, {
            acceptNode: node => node.matches(untranslated) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
        });
        while (walker.nextNode()) localizeElement(walker.currentNode, english);
    }

    function applyWorkbenchLanguage(locale) {
        document.documentElement.lang = locale;
        const english = locale === "en";
        if (!english && !languageObserver) return;
        languageObserver?.disconnect();
        localizeSubtree(els.app, english);
        if (!english) {
            languageObserver = null;
            return;
        }
        // Renderers insert both HTML fragments and individual text nodes.
        // Process new UI only, before paint, without re-running any action.
        languageObserver = new MutationObserver(records => {
            for (const record of records) {
                if (!record.target.isConnected) continue;
                if (record.type === "attributes") localizeElement(record.target, true);
                for (const node of record.addedNodes) {
                    if (node.isConnected) localizeSubtree(node, true);
                }
            }
            languageObserver.takeRecords();
        });
        languageObserver.observe(els.app, {
            childList: true, subtree: true, attributes: true, attributeFilter: translatedAttributes,
        });
    }

    // Restoring a cached panel must work after a language change while a
    // confirmation or request was pending. Serialize its source copy only.
    function sourcePanelMarkup(container) {
        if (!container) return "";
        if (!languageObserver) return container.innerHTML;
        const copy = container.cloneNode(true);
        const originalNodes = document.createTreeWalker(container, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
        const copiedNodes = document.createTreeWalker(copy, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
        while (originalNodes.nextNode()) {
            const node = originalNodes.currentNode;
            const clone = copiedNodes.nextNode();
            if (node.nodeType === Node.TEXT_NODE) clone.nodeValue = sourceCopy(node);
            else for (const name of translatedAttributes) {
                const attr = node.getAttributeNode(name);
                if (attr) clone.setAttribute(name, sourceCopy(attr));
            }
        }
        return copy.innerHTML;
    }
