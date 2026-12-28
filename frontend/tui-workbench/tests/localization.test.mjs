import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { runInNewContext } from "node:vm";

const load = path => readFile(new URL(path, import.meta.url), "utf8");
const englishMessages = JSON.parse(await load("../locales/en.json"));
const translate = runInNewContext(
    (await load("../src/02-localization.js")) + "\nenglishUiText",
    { englishMessages },
);
const han = /\p{Script=Han}/u;

test("published TUI navigation, actions and screen guidance have English copy", async () => {
    const fields = new Set([
        "label", "description", "title", "role", "label_template", "task_group", "placeholder",
        "submit_label", "summary", "primary_task", "primary_outcome", "empty_state_hint",
        "next_step_hint", "objective", "decision_output", "checkpoints", "empty_message",
        "error_message", "stale_message", "entry_empty_copy", "entry_help_steps",
    ]);
    const missing = new Set();
    function visit(node, key) {
        if (Array.isArray(node)) node.forEach(item => visit(item, key));
        else if (node && typeof node === "object") {
            for (const [field, child] of Object.entries(node)) visit(child, field);
        } else if (fields.has(key) && typeof node === "string" && han.test(node)) {
            const translated = translate(node);
            if (!translated || han.test(translated)) missing.add(node);
            if (key === "label_template") {
                const slots = value => (value.match(/\{[^{}]+\}/g) || []).sort();
                assert.deepEqual(slots(translated), slots(node));
            }
        }
    }
    for (const file of ["ia/tui_information_architecture.v1.json", "published/tui_operation_graph.published.json"]) {
        visit(JSON.parse(await load("../../../config/tui/" + file)));
    }
    assert.deepEqual([...missing], []);
});

test("dynamic chrome uses the same labels, leaving unknown copy unchanged", () => {
    assert.equal(translate("1 账户与持仓"), "1 Accounts & positions");
    assert.equal(translate("第 21–40 条，共 100 行"), "Rows 21–40 of 100");
    assert.equal(translate("本次已操作 1/2 / 操作 3 / 支撑 4 / 高级 5 / 匹配 6"),
        "Run 1/2 / Actions 3 / Checks 4 / Advanced 5 / Matches 6");
    assert.equal(translate("未知扩展标题"), "未知扩展标题");
});
