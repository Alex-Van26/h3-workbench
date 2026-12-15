#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h3_core 纯函数单测（不碰网络、不占显存）。

运行：/usr/bin/python3 tests/test_core.py
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import h3_core as core  # noqa: E402


class TestMath(unittest.TestCase):
    def test_snap_length(self):
        cases = {1: 5, 5: 5, 6: 22, 22: 22, 23: 39, 39: 39,
                 100: 107, 124: 124, 125: 141, 56: 56}
        for raw, want in cases.items():
            self.assertEqual(core.snap_length(raw), want, raw)

    def test_tokens_matches_manual(self):
        # 手册 §5 分档表
        self.assertEqual(core.est_tokens(704, 384, 124), 32736)
        self.assertEqual(core.est_tokens(1344, 768, 56), 56448)
        self.assertGreater(core.est_tokens(1344, 768, 124), core.TOKEN_BUDGET)
        self.assertEqual(core.est_tokens(480, 272, 124), 15810)

    def test_align32(self):
        # 向上对齐：只增不减
        self.assertEqual(core.align32(272), 288)
        self.assertEqual(core.align32(700), 704)
        self.assertEqual(core.align32(32), 32)
        self.assertEqual(core.align32(1), 32)
        self.assertEqual(core.align32(33), 64)
        self.assertEqual(core.align32(704) % 32, 0)

    def test_plan_default_ok(self):
        p = core.plan(704, 384, 124)
        self.assertEqual((p["width"], p["height"], p["length"]), (704, 384, 124))
        self.assertEqual(p["tokens"], 32736)
        self.assertFalse(p["adjusted"])

    def test_plan_rejects_over_budget_without_fit(self):
        with self.assertRaises(core.BudgetError):
            core.plan(1344, 768, 124, fit=False)

    def test_plan_shrinks_with_fit(self):
        p = core.plan(1344, 768, 124, fit=True)
        self.assertTrue(p["adjusted"])
        self.assertLessEqual(p["tokens"], core.TOKEN_BUDGET)
        self.assertEqual(p["width"] % 32, 0)
        self.assertEqual(p["height"] % 32, 0)
        self.assertEqual(p["length"] % 17, 5)

    def test_plan_snaps_length(self):
        self.assertEqual(core.plan(704, 384, 100)["length"], 107)

    def test_steps_capped(self):
        for bad in (0, 9, 30):
            with self.assertRaises(ValueError):
                core.plan(704, 384, 124, steps=bad)
        self.assertEqual(core.plan(704, 384, 124, steps=8)["steps"], 8)


class TestPrefixSplit(unittest.TestCase):
    def test_short_fits_one(self):
        self.assertEqual(core.split_prefix(56, 1280, 720, 22), [56])

    def test_two_segments_exact(self):
        self.assertEqual(core.split_prefix(73, 1280, 720, 22), [56, 39])

    def test_long_output_covers_target(self):
        L = core.split_prefix(480, 1280, 720, 22)
        out = sum(L) - 22 * (len(L) - 1)
        self.assertGreaterEqual(out, 480)
        self.assertTrue(all(x <= 56 for x in L))

    def test_overlap_too_big(self):
        with self.assertRaises(core.BudgetError):
            core.split_prefix(200, 1280, 720, 56)


class TestWorkflow(unittest.TestCase):
    def test_t2v_graph(self):
        wf = core.build_workflow("p", 704, 384, 124, 6, 1234)
        self.assertEqual(len(wf), 17)
        self.assertEqual(wf["12"]["inputs"]["prompt"], "p")
        self.assertEqual(wf["11"]["inputs"]["length"], 124)
        self.assertEqual(wf["17"]["inputs"]["codec"], "h264")
        self.assertEqual(wf["10"]["inputs"]["noise_seed"], 1234)
        # 禁止项 D2/D4/D5 的显式断言
        self.assertEqual(wf["17"]["inputs"]["format"], "auto")
        self.assertEqual(wf["1"]["inputs"]["type"], "minimax")
        self.assertEqual(wf["2"]["inputs"]["vae_name"], core.M_VAE_V)
        self.assertEqual(wf["3"]["inputs"]["vae_name"], core.M_VAE_A)

    def test_i2v_graph(self):
        wf = core.build_workflow("p", 704, 384, 124, 6, 1, image_name="x.png")
        self.assertEqual(len(wf), 18)
        self.assertEqual(wf["12"]["inputs"]["first_frame"], ["18", 0])
        self.assertEqual(wf["18"]["inputs"]["image"], "x.png")


class TestJobs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_csv(self):
        p = os.path.join(self.tmp, "a.csv")
        with open(p, "w", encoding="utf-8") as f:
            f.write("id,prompt,width,length,seed\n"
                    "a,hello world,704,100,7\n"
                    "b,\"with, comma\",1344,56,\n")
        jobs = core.load_jobs(p, defaults={"height": 384, "steps": 6})
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["length"], 100)
        self.assertEqual(jobs[0]["seed"], 7)
        self.assertEqual(jobs[1]["prompt"], "with, comma")
        self.assertIsNone(jobs[1]["seed"])
        self.assertEqual(jobs[1]["height"], 384)
        self.assertEqual(jobs[1]["length"], 56)

    def test_jsonl_and_flags(self):
        p = os.path.join(self.tmp, "a.jsonl")
        with open(p, "w", encoding="utf-8") as f:
            f.write(json.dumps({"prompt": "x", "enhance": "true"}) + "\n")
            f.write("# comment\n")
            f.write(json.dumps({"prompt": "y", "image": "~/a.png"}) + "\n")
        jobs = core.load_jobs(p)
        self.assertTrue(jobs[0]["enhance"])
        self.assertTrue(jobs[1]["image"].startswith(os.path.expanduser("~")))
        self.assertEqual(jobs[0]["id"], "j001")

    def test_txt(self):
        p = os.path.join(self.tmp, "a.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("one\n\n# skip\ntwo\n")
        self.assertEqual([j["prompt"] for j in core.load_jobs(p)], ["one", "two"])

    def test_missing_prompt(self):
        p = os.path.join(self.tmp, "bad.csv")
        with open(p, "w", encoding="utf-8") as f:
            f.write("id\n1\n")
        with self.assertRaises(ValueError):
            core.load_jobs(p)


class TestIO(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_slugify(self):
        self.assertEqual(core.slugify("rainy Tokyo, night!"), "rainy_Tokyo_night")
        self.assertEqual(core.slugify("雨夜东京街头"), "雨夜东京街头")
        self.assertEqual(core.slugify(""), "job")

    def test_copy_outputs_collision(self):
        src = os.path.join(self.tmp, "a.mp4")
        with open(src, "wb") as f:
            f.write(b"x")
        d = os.path.join(self.tmp, "out")
        first = core.copy_outputs([src], d, "001_a")
        second = core.copy_outputs([src], d, "001_a")
        self.assertEqual(os.path.basename(first[0]), "001_a.mp4")
        self.assertEqual(os.path.basename(second[0]), "001_a_2.mp4")

    def test_manifest_and_state(self):
        m = os.path.join(self.tmp, "manifest.jsonl")
        core.append_manifest(m, {"job_id": "a", "status": "done"})
        core.append_manifest(m, {"job_id": "b", "status": "failed"})
        with open(m, encoding="utf-8") as f:
            recs = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[1]["job_id"], "b")

        s = os.path.join(self.tmp, "state.json")
        st = {"jobs": {"a": {"status": "submitted", "prompt_id": "p1"}}}
        core.save_state(s, st)
        self.assertEqual(core.load_state(s), st)
        self.assertEqual(core.load_state(os.path.join(self.tmp, "nope.json")),
                         {"jobs": {}})

    def test_extract_outputs(self):
        entry = {"outputs": {
            "17": {"images": [{"filename": "a.mp4", "subfolder": ""}]},
            "9": {"text": ["x"]},
        }}
        self.assertEqual(core.extract_outputs(entry, "/tmp/o"), ["/tmp/o/a.mp4"])


class TestPrompt(unittest.TestCase):
    """H3 官方六段式：生成与校验。"""

    def test_build_ref2va_sections_in_order(self):
        import h3_prompt
        txt = h3_prompt.build_ref2va(
            ["a man in <Picture 1>"], "reference generation", "one shot",
            ["<Subject 1> (appears in [Shot 1]): fully_preserved - face"],
            "[Shot 1] he walks.", "room tone", "N/A")
        pos = [txt.find(x + ":") for x in h3_prompt.SECTIONS]
        self.assertTrue(all(p >= 0 for p in pos), pos)
        self.assertEqual(pos, sorted(pos))

    def test_validate_demo_ok(self):
        import h3_prompt
        res = h3_prompt.validate(h3_prompt.DEMO, n_refs=2)
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["stats"]["sections_found"], 6)

    def test_missing_section(self):
        import h3_prompt
        res = h3_prompt.validate("summary:\n[reference generation] x")
        self.assertTrue(any("缺少段落" in e for e in res["errors"]))

    def test_subject_count_mismatch(self):
        import h3_prompt
        res = h3_prompt.validate(h3_prompt.DEMO, n_refs=3)
        self.assertTrue(any("一一对应" in e for e in res["errors"]))

    def test_dialogue_needs_speaker(self):
        import h3_prompt
        res = h3_prompt.validate(h3_prompt.DEMO.replace("(S1): <d>", "<d>"))
        self.assertTrue(any("发言人 ID" in e for e in res["errors"]))

    def test_soundscape_no_dialogue(self):
        import h3_prompt
        bad = h3_prompt.DEMO.replace(
            "A chest freezer", "(S1) says: <d>[English] hi</d> A chest freezer")
        res = h3_prompt.validate(bad)
        self.assertTrue(any("overall_soundscape" in e for e in res["errors"]))

    def test_fl2va_instruction(self):
        import h3_prompt
        txt = h3_prompt.keyframe_instruction("fl2va", [(1, 0.0), (2, 5.5)])
        self.assertIn("5.50-second", txt)
        self.assertIn("Picture 2", txt)

    def test_compose_prompt_keeps_dialogue(self):
        import h3_project
        out = h3_project.compose_prompt(
            {"visual_action": "he closes the door", "dialogue_or_vo": "chill",
             "h3_speaker": "S1", "h3_voice": "a low voice"}, {})
        self.assertIn("(S1)", out)
        self.assertIn("<d>[English] chill</d>", out)


class TestInstances(unittest.TestCase):
    """多实例检查：用本地 HTTP mock 模拟第二个 ComfyUI。"""

    @classmethod
    def setUpClass(cls):
        import http.server
        import threading

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/system_stats":
                    body = json.dumps({"system": {"os": "darwin"}}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *a):
                pass

        cls.srv = http.server.HTTPServer(("127.0.0.1", 8197), H)
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_find(self):
        self.assertIn("http://127.0.0.1:8197",
                      core.find_comfy_instances([8197]))

    def test_guard_raises_on_second_instance(self):
        with self.assertRaises(core.PreflightError):
            core.check_single_instance("http://127.0.0.1:8188", ports=[8197])

    def test_guard_allows_when_target_matches(self):
        found = core.check_single_instance("http://127.0.0.1:8197", ports=[8197])
        self.assertEqual(found, ["http://127.0.0.1:8197"])

    def test_guard_allow_multi(self):
        found = core.check_single_instance("http://127.0.0.1:8188",
                                           allow_multi=True, ports=[8197])
        self.assertIn("http://127.0.0.1:8197", found)


if __name__ == "__main__":
    unittest.main(verbosity=2)
