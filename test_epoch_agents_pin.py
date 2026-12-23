import unittest

import trae_v5_client as V5


class TestEpochAgentsPin(unittest.TestCase):
    def test_epoch_compaction_pins_global_agents_md_instructions(self):
        agents_text = (
            "# AGENTS.md instructions for D:\\Codex\\demo\n\n"
            "<INSTRUCTIONS>\n"
            "# Codex 全局效率与交付规范\n"
            "Excel：:codex-file-citation{path=\"D:/绝对路径/文件.xlsx\" artifact_kind=\"workbook\" purpose=\"output\"}\n"
            "避免使用桌面端无法点击的 computer:/// 协议。\n"
            "</INSTRUCTIONS>"
        )
        turns = [
            {"role": "user", "content": "<environment_context>\n<cwd>D:\\Codex\\demo</cwd>\n</environment_context>"},
            {"role": "user", "content": agents_text},
            {"role": "user", "content": "能不能做一个上海退休年龄测算表？（根据最新政策）"},
        ]
        for i in range(8):
            turns.append({"role": "assistant", "content": f"step {i} " + ("x" * 4000)})
            turns.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"out {i} " + ("y" * 4000)})
        turns.append({"role": "user", "content": "继续"})
        for i in range(8, 12):
            turns.append({"role": "assistant", "content": f"late {i} " + ("m" * 4000)})
            turns.append({"role": "tool", "tool_call_id": f"l{i}", "content": f"lout {i} " + ("n" * 4000)})

        out = V5._format_history_epoch(
            turns, cache_key="agents-pin-test", max_chars=28000, tool_cap=8000
        )
        # Real root user task stays first (backward-compatible with existing contract)
        self.assertTrue(out.startswith("User: 能不能做一个上海退休年龄测算表？"))
        # Global AGENTS.md instructions MUST survive epoch compaction!
        self.assertIn(":codex-file-citation", out)
        self.assertIn("computer:///", out)
        # Environment boilerplate should NOT be pinned
        self.assertNotIn("<environment_context>", out)
        # Latest tool output still survives
        self.assertIn("lout 11", out)

        # Prefix stability within same epoch
        turns2 = list(turns) + [{"role": "assistant", "content": "done check"}]
        out2 = V5._format_history_epoch(
            turns2, cache_key="agents-pin-test", max_chars=28000, tool_cap=8000
        )
        self.assertTrue(out2.startswith(out))

    def test_epoch_compaction_caps_oversized_agents_md_and_dedups(self):
        big_agents = (
            "# AGENTS.md instructions for D:\\Codex\\demo\n\n<INSTRUCTIONS>\n"
            "TOP_RULE: keep-codex-file-citation\n"
            + ("R" * 40000)
            + "\n</INSTRUCTIONS>"
        )
        turns = [
            {"role": "user", "content": big_agents},
            {"role": "user", "content": big_agents},  # duplicate
            {"role": "user", "content": "ROOT_TASK: make workbook"},
        ]
        for i in range(6):
            turns.append({"role": "assistant", "content": f"a{i} " + ("x" * 6000)})
            turns.append({"role": "tool", "tool_call_id": f"t{i}", "content": f"o{i} " + ("y" * 6000)})

        out = V5._format_history_epoch(
            turns, cache_key="agents-cap-test", max_chars=40000, tool_cap=8000
        )
        self.assertTrue(out.startswith("User: ROOT_TASK: make workbook"))
        self.assertIn("TOP_RULE: keep-codex-file-citation", out)
        self.assertEqual(out.count("TOP_RULE: keep-codex-file-citation"), 1)
        self.assertLessEqual(len(out), 40000)


if __name__ == "__main__":
    unittest.main()
