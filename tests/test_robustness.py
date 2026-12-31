import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from routine_sweeper import cli, config, scan, sweep


def user(content):
    return json.dumps({"type": "user", "message": {"content": content}})


class RobustnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.proj = os.path.join(self.root, "projects", "p")
        self.reg = os.path.join(self.root, "sessions")
        os.makedirs(self.proj)
        os.makedirs(self.reg)

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, sid="s", lines=None, project=None):
        folder = project or self.proj
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, sid + ".jsonl")
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write("\n".join(lines or [user('<scheduled-task name="job">')]))
        os.utime(path, (time.time() - 100000, time.time() - 100000))
        return path

    def registry(self, name, data):
        path = os.path.join(self.reg, name + ".json")
        with open(path, "w") as f:
            json.dump(data, f)
        return path

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--claude-dir", self.root] + list(args))
        return code, out.getvalue(), err.getvalue()

    def test_transcript_junk_bom_tool_kickoff_and_image(self):
        self.session(lines=[json.dumps({"type": "user", "message": "bad"}),
                            user([{"type": "text", "text": 5}]),
                            user([{"type": "tool_result", "content": "x"}]),
                            user("<scheduled-task file='x' name='job'>"),
                            user([{"type": "image", "source": {}}])])
        s = next(scan.iter_sessions(self.root))
        self.assertEqual(s.routine_name, "job")
        self.assertTrue(s.is_engaged)
        self.assertEqual(sweep.plan(self.root, keep=0)[1][0][1], sweep.KEEP_ENGAGED)

    def test_marker_anchored_and_injected_prefixes(self):
        self.session(lines=[user('hello <scheduled-task name="job">')])
        self.assertFalse(next(scan.iter_sessions(self.root)).is_routine_run)
        for text in ("[Request interrupted by user", "This session is being continued elsewhere", "Base directory for this skill: /tmp", "<system-reminder>stuff"):
            self.assertFalse(scan._is_human_reply(text))
        self.assertTrue(scan._is_human_reply("<command-name>/foo"))
        self.assertTrue(scan._is_human_reply([{"type": "document"}]))

    def test_registry_junk_duplicates_and_invalid_pids(self):
        self.registry("junk", [])
        self.registry("dead", {"sessionId": "s", "pid": 999999999})
        self.registry("live", {"sessionId": "s", "pid": os.getpid()})
        for i, pid in enumerate((True, 1.9, "abc", None)):
            self.registry("bad%d" % i, {"sessionId": "bad%d" % i, "pid": pid})
        with mock.patch.object(scan, "_pid_alive", wraps=scan._pid_alive) as alive:
            result = scan.read_registry(self.root)
        self.assertTrue(result["s"]["alive"])
        self.assertEqual(len(result["s"]["paths"]), 2)
        self.assertTrue(all(result["bad%d" % i]["alive"] for i in range(4)))
        self.assertFalse(any(c.args[0] is True or c.args[0] == 1.9 for c in alive.call_args_list))

    def test_permission_error_is_alive(self):
        with mock.patch("os.path.isdir", return_value=False), mock.patch("os.kill", side_effect=PermissionError):
            self.assertTrue(scan._pid_alive(12345))
        with mock.patch("os.path.isdir", return_value=False), mock.patch("os.kill", side_effect=ProcessLookupError):
            self.assertFalse(scan._pid_alive(12345))

    def test_apply_live_recheck(self):
        path = self.session()
        candidates, _ = sweep.plan(self.root, keep=0)
        reg = self.registry("a", {"sessionId": "s", "pid": os.getpid()})
        report = sweep.apply(self.root, candidates)
        self.assertEqual(report["skipped"][0]["session_id"], "s")
        self.assertTrue(os.path.exists(path) and os.path.exists(reg))
        with self.assertRaises(sweep.LiveSessionError):
            sweep.delete_session(self.root, candidates[0][0], scan.read_registry(self.root))

    def test_duplicate_ids_and_registry_cleanup(self):
        old = self.session()
        new = self.session(project=os.path.join(self.root, "projects", "q"))
        os.utime(new, (time.time() - 50000, time.time() - 50000))
        candidates, protected = sweep.plan(self.root, keep=1)
        self.assertEqual([s.path for s, _, _ in candidates], [old])
        self.assertEqual([s.path for s, _, _ in protected], [new])
        self.registry("one", {"sessionId": "s", "pid": 999999999})
        self.registry("two", {"sessionId": "s", "pid": 999999999})
        candidates, _ = sweep.plan(self.root, keep=0)
        report = sweep.apply(self.root, candidates)
        self.assertEqual(len(report["deleted"]["s"]), 4)

    def test_sidecar_symlink_and_directory_transcript(self):
        path = self.session()
        target = os.path.join(self.root, "target")
        os.mkdir(target)
        os.symlink(target, os.path.join(self.proj, "s"))
        session = next(scan.iter_sessions(self.root))
        sweep.delete_session(self.root, session, {})
        self.assertTrue(os.path.isdir(target))
        os.mkdir(path)
        sweep.delete_session(self.root, session, {})
        self.assertTrue(os.path.isdir(path))

    def test_errors_continue(self):
        self.session("a")
        b = self.session("b")
        candidates, _ = sweep.plan(self.root, keep=0)
        original = os.remove
        def remove(path):
            if path.endswith("a.jsonl"):
                raise OSError("failure")
            return original(path)
        with mock.patch("os.remove", side_effect=remove):
            report = sweep.apply(self.root, candidates)
        self.assertEqual(len(report["errors"]), 1)
        self.assertFalse(os.path.exists(b))

    def test_policy_validation(self):
        for key, values in {"keep": [-1, True, 1.1, "1"], "older_than_days": [-1, float("nan"), float("inf"), True, "1"], "live_window_minutes": [-1, float("nan"), float("inf"), True, "1"], "whitelist": ["x", [1]], "include_engaged": [1, "false"]}.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    sweep.plan(self.root, **{key: value})
        self.session()
        self.assertEqual(len(sweep.plan(self.root, keep=0, older_than_days=0, whitelist=[""])[0]), 1)

    def test_config_errors_and_bom(self):
        path = os.path.join(self.root, "routine-sweeper.json")
        for value in ({"keep": "abc"}, {"include_engaged": "false"}, [], {"unknown": 1}):
            with open(path, "w") as f:
                json.dump(value, f)
            with self.assertRaises(ValueError):
                config.load(self.root)
            self.assertEqual(self.run_cli("status")[0], 2)
        with open(path, "w", encoding="utf-8-sig") as f:
            json.dump({"keep": 2}, f)
        self.assertEqual(config.load(self.root)["keep"], 2)

    def test_json_and_cli_validation(self):
        self.session()
        code, output, _ = self.run_cli("sweep", "--keep", "0", "--yes", "--dry-run", "--json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(output)["dry_run"])
        code, output, _ = self.run_cli("sweep", "--keep", "0", "--yes", "--json")
        self.assertEqual(code, 0)
        self.assertIn("s", json.loads(output)["deleted"])
        for value in ("nan", "inf", "1e999", ""):
            with self.assertRaises(SystemExit) as exc, contextlib.redirect_stderr(io.StringIO()):
                self.run_cli("scan", "--older-than", value)
            self.assertEqual(exc.exception.code, 2)

    def test_json_refusal(self):
        self.session()
        self.registry("desktop", {"sessionId": "other", "pid": os.getpid(), "entrypoint": "claude-desktop"})
        code, output, _ = self.run_cli("sweep", "--keep", "0", "--yes", "--json")
        self.assertEqual(code, 3)
        self.assertIn("error", json.loads(output))
