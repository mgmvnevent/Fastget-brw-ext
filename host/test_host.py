from __future__ import annotations

import copy
import json
import os
import pathlib
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
import urllib.error
import urllib.request
from unittest import mock

HOST_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HOST_DIR)
import ytdlp_host  # noqa: E402

TEST_YT_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
TEST_AD_GATED_YT_URL = "https://www.youtube.com/watch?v=lkotmZNWq5I"
HOST_BAT = os.path.join(HOST_DIR, "ytdlp_host.bat")


def encode_native_msg(obj: dict) -> bytes:
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return struct.pack("<I", len(data)) + data


def read_native_msg(stream) -> dict | None:
    hdr = stream.read(4)
    if not hdr or len(hdr) < 4:
        return None
    length = struct.unpack("<I", hdr)[0]
    body = stream.read(length)
    if len(body) < length:
        raise AssertionError(f"Truncated frame: expected {length}, got {len(body)}")
    return json.loads(body.decode("utf-8"))


class UnitTests(unittest.TestCase):
    def test_validate_url(self):
        self.assertEqual(
            ytdlp_host.validate_url("  https://www.youtube.com/watch?v=abc  "),
            "https://www.youtube.com/watch?v=abc",
        )
        for bad in ("", "file:///C:/test.txt", "javascript:alert(1)", "ftp://example.com/a", None, 123):
            with self.assertRaises(ValueError):
                ytdlp_host.validate_url(bad)

    def test_sanitize_filename(self):
        self.assertEqual(ytdlp_host.sanitize_filename('Video: A/B*C? "Test" <1>|2.'), "Video_ A_B_C_ _Test_ _1__2")
        self.assertEqual(ytdlp_host.sanitize_filename("CON"), "_CON")
        self.assertEqual(ytdlp_host.sanitize_filename("   ...  "), "video")
        self.assertLessEqual(len(ytdlp_host.sanitize_filename("x" * 200, max_len=50)), 50)
        # Non-BMP emojis removed while Vietnamese diacritics remain intact
        self.assertEqual(
            ytdlp_host.sanitize_filename("🍃Xanh Playlist 2🍃TAN LÀM, BẬT NHẠC| Nhạc R&B", strip_non_bmp=True),
            "Xanh Playlist 2TAN LÀM, BẬT NHẠC_ Nhạc R&B",
        )

    def test_wait_for_direct_url_ready(self):
        class FakeResp:
            status = 206
            headers = {"Content-Range": "bytes 0-63/48889082"}

            def read(self, _n=-1):
                return b"\x00" * 64

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        err403 = urllib.error.HTTPError("https://example.com", 403, "Forbidden", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=[err403, err403, FakeResp()]) as m_open:
            with mock.patch("time.sleep", return_value=None):
                res = ytdlp_host.wait_for_direct_url_ready("https://example.com/v", timeout_sec=10.0, poll_interval=0.1)
        self.assertTrue(res["ready"])
        self.assertEqual(res["http_status"], 206)
        self.assertEqual(res["verified_size"], 48889082)
        self.assertEqual(m_open.call_count, 3)

        # Persistent 403 raises RuntimeError
        with mock.patch("urllib.request.urlopen", side_effect=err403):
            with mock.patch("time.sleep", return_value=None):
                with self.assertRaises(RuntimeError):
                    ytdlp_host.wait_for_direct_url_ready("https://example.com/v", timeout_sec=0.2, poll_interval=0.1)

    def test_parse_progress_lines(self):
        job = {}
        self.assertTrue(
            ytdlp_host.parse_progress_line(
                "[download]  42.5% of ~  15.20MiB at    3.50MiB/s ETA 00:03", job
            )
        )
        self.assertAlmostEqual(job["progress"], 42.5)
        self.assertEqual(job["speed"], "3.50MiB/s")
        self.assertEqual(job["eta"], "00:03")

        job2 = {}
        self.assertTrue(
            ytdlp_host.parse_progress_line(
                "[#1a2b3c 12MiB/45MiB(26%) CN:16 DL:14MiB ETA:2s]", job2
            )
        )
        self.assertEqual(job2["progress"], 26.0)
        self.assertEqual(job2["connections"], 16)
        self.assertEqual(job2["speed"], "14MiB/s")
        self.assertEqual(job2["eta"], "2s")

        job3 = {}
        self.assertTrue(
            ytdlp_host.parse_progress_line(
                '[Merger] Merging formats into "C:\\Downloads\\Me at the zoo.mp4"', job3
            )
        )
        self.assertEqual(job3["stage"], "merging")
        self.assertEqual(job3["final_file"], r"C:\Downloads\Me at the zoo.mp4")

        job4 = {}
        self.assertTrue(
            ytdlp_host.parse_progress_line(
                r"ANTIGRAVITY_FINAL_FILE:C:\Downloads\final.mp4", job4
            )
        )
        self.assertEqual(job4["final_file"], r"C:\Downloads\final.mp4")

    def test_build_idm_command(self):
        cmd = ytdlp_host.build_idm_command(
            r"C:\Program Files (x86)\Internet Download Manager\IDMan.exe",
            "https://example.com/file.mp4",
            r"C:\Users\Admin\Downloads",
            "file.mp4",
        )
        self.assertEqual(
            cmd,
            [
                r"C:\Program Files (x86)\Internet Download Manager\IDMan.exe",
                "/d",
                "https://example.com/file.mp4",
                "/p",
                r"C:\Users\Admin\Downloads",
                "/f",
                "file.mp4",
            ],
        )

    def test_download_dir_memory_and_browse_folder(self):
        saved_cfg_backup = None
        if os.path.exists(ytdlp_host.CONFIG_PATH):
            with open(ytdlp_host.CONFIG_PATH, "rb") as f:
                saved_cfg_backup = f.read()
        orig_settings = dict(ytdlp_host.SETTINGS)
        temp_dirs = [tempfile.mkdtemp(prefix=f"ytdlp_dir_{i}_") for i in range(7)]
        try:
            # Record 7 folders -> recent_dirs keeps newest 6, deduplicated case-insensitively
            for d in temp_dirs:
                ytdlp_host._record_download_dir(d)
            # Re-recording an earlier dir (case variant on case-insensitive FS) moves it to front without duplicating
            alt_case = temp_dirs[2].lower()
            use_alt = os.name == "nt" or (os.path.exists(alt_case) and os.path.samefile(alt_case, temp_dirs[2]))
            ytdlp_host._record_download_dir(alt_case if use_alt else temp_dirs[2])
            self.assertTrue(os.path.samefile(ytdlp_host.SETTINGS["download_dir"], temp_dirs[2]))
            self.assertEqual(len(ytdlp_host.SETTINGS["recent_dirs"]), ytdlp_host.MAX_RECENT_DIRS)
            self.assertTrue(os.path.samefile(ytdlp_host.SETTINGS["recent_dirs"][0], temp_dirs[2]))

            with open(ytdlp_host.CONFIG_PATH, "r", encoding="utf-8") as f:
                disk_cfg = json.load(f)
            self.assertTrue(os.path.samefile(disk_cfg["download_dir"], temp_dirs[2]))

            # handle_browse_folder: selected
            with mock.patch.object(ytdlp_host, "_run_folder_picker_dialog", return_value=temp_dirs[0]):
                with mock.patch.object(ytdlp_host, "send_msg") as m_send:
                    res = ytdlp_host.handle_browse_folder({})
            self.assertTrue(res["selected"])
            self.assertEqual(os.path.normcase(res["download_dir"]), os.path.normcase(temp_dirs[0]))
            m_send.assert_called_once()
            self.assertEqual(m_send.call_args[0][0]["type"], "settings_updated")

            # handle_browse_folder: cancelled -> keeps temp_dirs[0]
            with mock.patch.object(ytdlp_host, "_run_folder_picker_dialog", return_value=None):
                res_cancel = ytdlp_host.handle_browse_folder({})
            self.assertFalse(res_cancel["selected"])
            self.assertEqual(os.path.normcase(res_cancel["download_dir"]), os.path.normcase(temp_dirs[0]))
        finally:
            ytdlp_host.SETTINGS.clear()
            ytdlp_host.SETTINGS.update(orig_settings)
            if saved_cfg_backup is None:
                if os.path.exists(ytdlp_host.CONFIG_PATH):
                    os.remove(ytdlp_host.CONFIG_PATH)
            else:
                with open(ytdlp_host.CONFIG_PATH, "wb") as f:
                    f.write(saved_cfg_backup)
            for d in temp_dirs:
                shutil.rmtree(d, ignore_errors=True)

    def test_customization_and_args(self):
        self.assertEqual(ytdlp_host._sanitize_rate_limit(" 2.5m "), "2.5M")
        self.assertEqual(ytdlp_host._sanitize_rate_limit(""), "")
        with self.assertRaises(ValueError):
            ytdlp_host._sanitize_rate_limit("invalid_rate", strict=True)

        tpl_only = ytdlp_host._resolve_output_template(r"C:\Dl", "title_only")
        self.assertTrue(tpl_only.endswith("%(title).120B.%(ext)s"))
        tpl_up = ytdlp_host._resolve_output_template(r"C:\Dl", "uploader_title")
        self.assertIn("%(uploader).40B", tpl_up)

        tools = {
            "yt_dlp": "yt-dlp.exe",
            "aria2c": "aria2c.exe",
            "ffmpeg": r"C:\ffmpeg\ffmpeg.exe",
            "node": "node.exe",
        }
        cmd = ytdlp_host._build_download_args(
            tools=tools,
            url="https://www.youtube.com/watch?v=abc",
            preset="best_mp4",
            format_id=None,
            merge_audio=True,
            download_dir=r"C:\Dl",
            use_aria2c=True,
            embed_subs=False,
            rate_limit="2M",
            aria2c_connections=8,
            filename_template="title_only",
        )
        self.assertIn("--continue", cmd)
        self.assertIn("--limit-rate", cmd)
        self.assertEqual(cmd[cmd.index("--limit-rate") + 1], "2M")
        aria_arg = cmd[cmd.index("--downloader-args") + 1]
        self.assertIn("-x 8 -s 8", aria_arg)
        self.assertIn("--max-download-limit=2M", aria_arg)

    def test_v2_features_and_security(self):
        # 1. Time range validation
        self.assertIsNone(ytdlp_host._validate_time_range("", ""))
        self.assertEqual(ytdlp_host._validate_time_range("01:20", "03:45"), "*01:20-03:45")
        self.assertEqual(ytdlp_host._validate_time_range("15", ""), "*15-inf")
        with self.assertRaises(ValueError):
            ytdlp_host._validate_time_range("abc", "10")
        with self.assertRaises(ValueError):
            ytdlp_host._validate_time_range("03:00", "01:00")

        # 2. Conflict rename helper
        td = tempfile.mkdtemp(prefix="ytdlp_rename_")
        try:
            src1 = os.path.join(td, "src1.mp4")
            src2 = os.path.join(td, "src2.mp4")
            dest = os.path.join(td, "out")
            os.makedirs(dest, exist_ok=True)
            with open(os.path.join(dest, "video.mp4"), "wb") as f:
                f.write(b"existing")
            with open(src1, "wb") as f:
                f.write(b"new1")
            with open(src2, "wb") as f:
                f.write(b"new2")
            r1 = ytdlp_host._move_with_unique_name(src1, dest)
            self.assertEqual(os.path.basename(r1), "video.mp4" if False else "src1.mp4")
            # Now test exact collision with "video.mp4"
            v_src1 = os.path.join(td, "video.mp4")
            with open(v_src1, "wb") as f:
                f.write(b"v1")
            m1 = ytdlp_host._move_with_unique_name(v_src1, dest)
            self.assertEqual(os.path.basename(m1), "video (1).mp4")
            v_src2 = os.path.join(td, "video.mp4")
            with open(v_src2, "wb") as f:
                f.write(b"v2")
            m2 = ytdlp_host._move_with_unique_name(v_src2, dest)
            self.assertEqual(os.path.basename(m2), "video (2).mp4")
        finally:
            shutil.rmtree(td, ignore_errors=True)

        # 3. Category routing
        orig_settings = dict(ytdlp_host.SETTINGS)
        cat_td = tempfile.mkdtemp(prefix="ytdlp_cat_")
        try:
            vdir = os.path.join(cat_td, "V")
            adir = os.path.join(cat_td, "A")
            ytdlp_host.SETTINGS["use_category_dirs"] = True
            ytdlp_host.SETTINGS["video_dir"] = vdir
            ytdlp_host.SETTINGS["audio_dir"] = adir
            self.assertEqual(ytdlp_host._resolve_target_dir(is_audio=False), os.path.abspath(vdir))
            self.assertEqual(ytdlp_host._resolve_target_dir(is_audio=True), os.path.abspath(adir))
        finally:
            ytdlp_host.SETTINGS.clear()
            ytdlp_host.SETTINGS.update(orig_settings)
            shutil.rmtree(cat_td, ignore_errors=True)

        # 4. Ephemeral cookies file creation & removal
        ck_path = ytdlp_host._write_ephemeral_cookies("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\ta\tb\n")
        self.assertTrue(ck_path and os.path.isfile(ck_path))
        ytdlp_host._remove_ephemeral_cookie_file(ck_path)
        self.assertFalse(os.path.exists(ck_path))

        # 5. _build_download_args v2 flags (section disables aria2c, SponsorBlock, thumbnail, chapters, cookies)
        tools = {"yt_dlp": "yt-dlp.exe", "aria2c": "aria2c.exe", "ffmpeg": r"C:\ffmpeg\ffmpeg.exe", "node": "node.exe"}
        clip_cmd = ytdlp_host._build_download_args(
            tools=tools,
            url="https://www.youtube.com/watch?v=abc",
            preset="audio_mp3",
            format_id=None,
            merge_audio=True,
            download_dir=r"C:\Dl",
            use_aria2c=True,
            embed_subs=False,
            section="*00:10-00:30",
            split_chapters=True,
            embed_thumbnail=True,
            sponsorblock_mode="all",
            conflict_policy="overwrite",
            cookies_file=r"C:\tmp\ck.txt",
        )
        self.assertNotIn("--downloader", clip_cmd)
        self.assertIn("--download-sections", clip_cmd)
        self.assertEqual(clip_cmd[clip_cmd.index("-f") + 1], "ba[protocol^=m3u8]/ba/b")
        self.assertIn("--split-chapters", clip_cmd)
        self.assertIn("--embed-thumbnail", clip_cmd)
        self.assertIn("--add-metadata", clip_cmd)
        self.assertIn("--sponsorblock-remove", clip_cmd)
        self.assertIn("--force-overwrites", clip_cmd)
        self.assertIn("--cookies", clip_cmd)

    def test_queue_and_job_lifecycle(self):
        saved_jobs_backup = None
        if os.path.exists(ytdlp_host.JOBS_STATE_PATH):
            with open(ytdlp_host.JOBS_STATE_PATH, "rb") as f:
                saved_jobs_backup = f.read()
        saved_tomb_backup = None
        if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
            with open(ytdlp_host.JOBS_TOMBSTONES_PATH, "rb") as f:
                saved_tomb_backup = f.read()
        orig_jobs = dict(ytdlp_host.JOBS)
        orig_queue = list(ytdlp_host.JOB_QUEUE)
        orig_running = set(ytdlp_host.RUNNING_JOB_IDS)
        orig_deleted_ids = set(ytdlp_host.LOCALLY_DELETED_IDS)
        orig_deleted_revs = dict(ytdlp_host.LOCALLY_DELETED_REVS)
        orig_settings = dict(ytdlp_host.SETTINGS)
        temp_dl = tempfile.mkdtemp(prefix="ytdlp_q_test_")

        try:
            ytdlp_host.JOBS.clear()
            ytdlp_host.JOB_QUEUE.clear()
            ytdlp_host.RUNNING_JOB_IDS.clear()
            ytdlp_host.LOCALLY_DELETED_IDS.clear()
            ytdlp_host.LOCALLY_DELETED_REVS.clear()
            if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
                os.remove(ytdlp_host.JOBS_TOMBSTONES_PATH)
            ytdlp_host.SETTINGS["max_concurrent"] = 1

            # Simulate job 1 already running so job 2 stays queued
            j1 = {
                "id": "job1",
                "url": TEST_YT_URL,
                "title": "Job 1",
                "preset": "best_mp4",
                "status": "running",
                "stage": "downloading",
                "progress": 25.0,
                "download_dir": temp_dl,
                "temp_files": [],
                "created_at": 1.0,
            }
            ytdlp_host.JOBS["job1"] = j1
            ytdlp_host.RUNNING_JOB_IDS.add("job1")

            with mock.patch.object(ytdlp_host, "_emit_job"):
                r2 = ytdlp_host.handle_start_download({
                    "url": TEST_YT_URL,
                    "title": "Job 2",
                    "preset": "720p",
                    "download_dir": temp_dl,
                })
                j2_id = r2["job"]["id"]
                self.assertEqual(ytdlp_host.JOBS[j2_id]["status"], "queued")
                self.assertIn(j2_id, ytdlp_host.JOB_QUEUE)

                # Pause queued job 2
                ytdlp_host.handle_pause_download(j2_id)
                self.assertEqual(ytdlp_host.JOBS[j2_id]["status"], "paused")
                self.assertNotIn(j2_id, ytdlp_host.JOB_QUEUE)

                # Pause all pauses running job1 too
                with mock.patch.object(ytdlp_host, "_kill_proc_tree"):
                    ytdlp_host.handle_pause_all()
                self.assertIn("job1", ytdlp_host.PAUSED_JOBS)

                # Cancel job2 cleans up partial files inside temp_dl
                part_file = os.path.join(temp_dl, "partial.mp4.part")
                with open(part_file, "wb") as pf:
                    pf.write(b"123")
                ytdlp_host.JOBS[j2_id]["temp_files"] = [os.path.join(temp_dl, "partial.mp4")]
                ytdlp_host.handle_cancel_download(j2_id)
                self.assertEqual(ytdlp_host.JOBS[j2_id]["status"], "cancelled")
                self.assertFalse(os.path.exists(part_file))

                # Resume cancelled job2 -> queued with progress reset
                ytdlp_host.handle_resume_download(j2_id)
                self.assertEqual(ytdlp_host.JOBS[j2_id]["status"], "queued")
                self.assertEqual(ytdlp_host.JOBS[j2_id]["progress"], 0.0)

                # Failed job retried via retry_failed
                ytdlp_host.JOBS["job1"]["status"] = "failed"
                ytdlp_host.RUNNING_JOB_IDS.discard("job1")
                ytdlp_host.PAUSED_JOBS.discard("job1")
                with mock.patch.object(ytdlp_host, "_schedule_queue"):
                    ytdlp_host.handle_retry_failed()
                self.assertEqual(ytdlp_host.JOBS["job1"]["status"], "queued")

                # Remove job removes from JOBS
                ytdlp_host.handle_remove_job(j2_id)
                self.assertNotIn(j2_id, ytdlp_host.JOBS)
        finally:
            ytdlp_host.JOBS.clear()
            ytdlp_host.JOBS.update(orig_jobs)
            ytdlp_host.JOB_QUEUE[:] = orig_queue
            ytdlp_host.RUNNING_JOB_IDS.clear()
            ytdlp_host.RUNNING_JOB_IDS.update(orig_running)
            ytdlp_host.PAUSED_JOBS.clear()
            ytdlp_host.CANCELLED_JOBS.clear()
            ytdlp_host.LOCALLY_DELETED_IDS.clear()
            ytdlp_host.LOCALLY_DELETED_IDS.update(orig_deleted_ids)
            ytdlp_host.LOCALLY_DELETED_REVS.clear()
            ytdlp_host.LOCALLY_DELETED_REVS.update(orig_deleted_revs)
            ytdlp_host.SETTINGS.clear()
            ytdlp_host.SETTINGS.update(orig_settings)
            shutil.rmtree(temp_dl, ignore_errors=True)
            if saved_jobs_backup is None:
                if os.path.exists(ytdlp_host.JOBS_STATE_PATH):
                    os.remove(ytdlp_host.JOBS_STATE_PATH)
            else:
                with open(ytdlp_host.JOBS_STATE_PATH, "wb") as f:
                    f.write(saved_jobs_backup)
            if saved_tomb_backup is None:
                if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
                    os.remove(ytdlp_host.JOBS_TOMBSTONES_PATH)
            else:
                with open(ytdlp_host.JOBS_TOMBSTONES_PATH, "wb") as f:
                    f.write(saved_tomb_backup)

    def test_v2_hardening_regressions(self):
        temp_dl = tempfile.mkdtemp(prefix="ytdlp_hardening_")
        saved_jobs_backup = None
        if os.path.exists(ytdlp_host.JOBS_STATE_PATH):
            with open(ytdlp_host.JOBS_STATE_PATH, "rb") as f:
                saved_jobs_backup = f.read()
        saved_tomb_backup = None
        if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
            with open(ytdlp_host.JOBS_TOMBSTONES_PATH, "rb") as f:
                saved_tomb_backup = f.read()
        saved_cfg_backup = None
        if os.path.exists(ytdlp_host.CONFIG_PATH):
            with open(ytdlp_host.CONFIG_PATH, "rb") as f:
                saved_cfg_backup = f.read()

        orig_jobs = dict(ytdlp_host.JOBS)
        orig_queue = list(ytdlp_host.JOB_QUEUE)
        orig_running = set(ytdlp_host.RUNNING_JOB_IDS)
        orig_tokens = dict(ytdlp_host.WORKER_TOKENS)
        orig_deleted_ids = set(ytdlp_host.LOCALLY_DELETED_IDS)
        orig_deleted_revs = dict(ytdlp_host.LOCALLY_DELETED_REVS)
        orig_settings = dict(ytdlp_host.SETTINGS)
        try:
            ytdlp_host.JOBS.clear()
            ytdlp_host.JOB_QUEUE.clear()
            ytdlp_host.RUNNING_JOB_IDS.clear()
            ytdlp_host.WORKER_TOKENS.clear()
            ytdlp_host.LOCALLY_DELETED_IDS.clear()
            ytdlp_host.LOCALLY_DELETED_REVS.clear()
            with open(ytdlp_host.JOBS_STATE_PATH, "w", encoding="utf-8") as f:
                f.write("[]")
            if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
                os.remove(ytdlp_host.JOBS_TOMBSTONES_PATH)

            # 1. Removing a completed job preserves its finished output file even if present in temp_files
            finished_file = os.path.join(temp_dl, "finished.mp4")
            with open(finished_file, "wb") as f:
                f.write(b"media-ok")
            ytdlp_host.JOBS["done1"] = {
                "id": "done1",
                "status": "completed",
                "download_dir": temp_dl,
                "final_file": finished_file,
                "temp_files": [finished_file],
                "created_at": 100.0,
            }
            ytdlp_host.handle_remove_job("done1")
            self.assertTrue(os.path.isfile(finished_file))

            # 2. save_jobs preserves >30 queued/active jobs without truncation
            for idx in range(35):
                jid = f"q_{idx}"
                ytdlp_host.JOBS[jid] = {
                    "id": jid,
                    "status": "queued",
                    "download_dir": temp_dl,
                    "created_at": 200.0 + idx,
                }
            ytdlp_host.save_jobs()
            self.assertEqual(len(ytdlp_host.JOBS), 35)
            with open(ytdlp_host.JOBS_STATE_PATH, "r", encoding="utf-8") as f:
                self.assertEqual(len(json.load(f)), 35)

            # 3. _schedule_queue never spawns a second worker while job_id is still in RUNNING_JOB_IDS
            ytdlp_host.JOBS.clear()
            ytdlp_host.JOB_QUEUE.clear()
            ytdlp_host.JOBS["dup1"] = {"id": "dup1", "status": "queued", "download_dir": temp_dl, "created_at": 1.0}
            ytdlp_host.JOB_QUEUE.append("dup1")
            ytdlp_host.RUNNING_JOB_IDS.add("dup1")
            ytdlp_host.SETTINGS["max_concurrent"] = 3
            with mock.patch("threading.Thread") as m_thread:
                ytdlp_host._schedule_queue()
                m_thread.assert_not_called()
            self.assertIn("dup1", ytdlp_host.JOB_QUEUE)
            ytdlp_host.RUNNING_JOB_IDS.discard("dup1")
            ytdlp_host.JOBS.pop("dup1", None)
            ytdlp_host.JOB_QUEUE.clear()

            # 4. _apply_settings_dict is atomic when validation fails
            ytdlp_host.SETTINGS["download_dir"] = temp_dl
            ytdlp_host.save_settings()
            other_dir = os.path.join(temp_dl, "subdir")
            os.makedirs(other_dir, exist_ok=True)
            with self.assertRaises(ValueError):
                ytdlp_host._apply_settings_dict({"download_dir": other_dir, "rate_limit": "bad_value"})
            self.assertEqual(ytdlp_host.SETTINGS["download_dir"], temp_dl)
            with open(ytdlp_host.CONFIG_PATH, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f)["download_dir"], temp_dl)

            # 5. wait_for_direct_url_ready rejects text/html and never mistakes 64B 206 Content-Length for full size
            class HtmlResp:
                status = 200
                headers = {"Content-Type": "text/html; charset=utf-8", "Content-Length": "1024"}
                def read(self, _n=-1): return b"<html>"
                def __enter__(self): return self
                def __exit__(self, *_a): return False

            with mock.patch("urllib.request.urlopen", return_value=HtmlResp()):
                with self.assertRaises(RuntimeError):
                    ytdlp_host.wait_for_direct_url_ready("https://example.com/file.mp4", timeout_sec=1.0)

            class PartialNoRangeResp:
                status = 206
                headers = {"Content-Type": "video/mp4", "Content-Length": "64"}
                def read(self, _n=-1): return b"\x00" * 64
                def __enter__(self): return self
                def __exit__(self, *_a): return False

            with mock.patch("urllib.request.urlopen", return_value=PartialNoRangeResp()):
                r206 = ytdlp_host.wait_for_direct_url_ready("https://example.com/file.mp4", timeout_sec=1.0)
                self.assertIsNone(r206["verified_size"])

            # 6. Fractional timestamps & update_ytdlp error propagation
            self.assertEqual(ytdlp_host._validate_time_range("12.5", "13.2"), "*12.5-13.2")
            with mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp.exe"}):
                with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="", stderr="ERROR: update failed")):
                    with self.assertRaises(RuntimeError):
                        ytdlp_host.handle_update_ytdlp()

            # 7. Staging containment rejects paths outside stage_dir and empty stage fails
            stage_dir = os.path.join(temp_dl, ".ytdlp_stage_bad")
            outside_file = os.path.join(temp_dl, "outside.mp4")
            os.makedirs(stage_dir, exist_ok=True)
            with open(outside_file, "wb") as f:
                f.write(b"outside")
            res_stage = ytdlp_host._finalize_staged_outputs(
                work_dir=stage_dir,
                target_dir=temp_dl,
                policy="rename",
                split_chapters=False,
                final_cand=outside_file,
                cookie_file=None,
            )
            self.assertIsNone(res_stage)
            self.assertTrue(os.path.isfile(outside_file))

            # 8. _redact_url strips userinfo & fragment even without query
            self.assertEqual(
                ytdlp_host._redact_url("https://user:secret@example.com/video#frag"),
                "https://example.com/video",
            )

            # 9. _to_bool parses string "false" safely in imported settings
            applied = ytdlp_host._apply_settings_dict({"use_browser_cookies": "false"})
            self.assertFalse(applied["use_browser_cookies"])

            # 10. wait_for_direct_url_ready sniffs HTML body even if Content-Type is octet-stream
            class DisguisedHtmlResp:
                status = 200
                headers = {"Content-Type": "application/octet-stream", "Content-Length": "512"}
                def read(self, _n=-1): return b"<!DOCTYPE html><html>login</html>"
                def __enter__(self): return self
                def __exit__(self, *_a): return False

            with mock.patch("urllib.request.urlopen", return_value=DisguisedHtmlResp()):
                with self.assertRaises(RuntimeError):
                    ytdlp_host.wait_for_direct_url_ready("https://example.com/file.mp4", timeout_sec=1.0)

            # 11. Rapid pause on scheduled/queued job never gets overwritten by starting worker
            ytdlp_host.JOBS["rq1"] = {
                "id": "rq1",
                "url": TEST_YT_URL,
                "status": "queued",
                "download_dir": temp_dl,
                "progress": 10.0,
                "created_at": 1.0,
            }
            ytdlp_host.JOB_QUEUE.append("rq1")
            ytdlp_host.RUNNING_JOB_IDS.add("rq1")
            with mock.patch.object(ytdlp_host, "send_msg"):
                ytdlp_host.handle_pause_download("rq1")
                self.assertEqual(ytdlp_host.JOBS["rq1"]["status"], "paused")
                self.assertNotIn("rq1", ytdlp_host.PAUSED_JOBS)
                with mock.patch.object(ytdlp_host, "_run_ytdlp_attempt") as m_run:
                    with mock.patch.object(ytdlp_host, "_schedule_queue"):
                        ytdlp_host._download_worker("rq1", None)
                        m_run.assert_not_called()
            self.assertEqual(ytdlp_host.JOBS["rq1"]["status"], "paused")
            ytdlp_host.RUNNING_JOB_IDS.discard("rq1")

            # 12. _job_public_view strips large internal fields
            pub = ytdlp_host._job_public_view({"id": "x1", "status": "queued", "params": {"a": 1}, "temp_files": ["a"]})
            self.assertNotIn("params", pub)
            self.assertNotIn("temp_files", pub)

            # 13. Concurrent save_jobs merges unseen jobs on disk instead of clobbering sibling host
            with open(ytdlp_host.JOBS_STATE_PATH, "w", encoding="utf-8") as f:
                json.dump([{"id": "sibling1", "status": "completed", "created_at": 10.0, "rev": 2}], f)
            ytdlp_host.JOBS.clear()
            ytdlp_host.JOBS["host2_job"] = {"id": "host2_job", "status": "completed", "created_at": 20.0, "rev": 1}
            ytdlp_host.save_jobs()
            self.assertIn("sibling1", ytdlp_host.JOBS)
            self.assertIn("host2_job", ytdlp_host.JOBS)

            # 14. pause_all does not override an already cancelled reserved slot
            ytdlp_host.JOBS["c1"] = {"id": "c1", "status": "cancelled", "created_at": 5.0}
            ytdlp_host.RUNNING_JOB_IDS.add("c1")
            ytdlp_host.handle_pause_all()
            self.assertNotIn("c1", ytdlp_host.PAUSED_JOBS)
            ytdlp_host.RUNNING_JOB_IDS.discard("c1")

            # 15. clear_history removes failed job partial files & ephemeral cookies
            fail_stage = os.path.join(temp_dl, ".ytdlp_stage_fail1")
            os.makedirs(fail_stage, exist_ok=True)
            with open(os.path.join(fail_stage, "part.tmp"), "wb") as f:
                f.write(b"x")
            ytdlp_host.JOBS["fail1"] = {
                "id": "fail1",
                "status": "failed",
                "download_dir": temp_dl,
                "stage_dir": fail_stage,
                "created_at": 2.0,
            }
            ytdlp_host.EPHEMERAL_COOKIES["fail1"] = "cookie-data"
            ytdlp_host.handle_request({"action": "clear_history"})
            self.assertNotIn("fail1", ytdlp_host.EPHEMERAL_COOKIES)
            self.assertFalse(os.path.exists(fail_stage))

            # 16. handle_start_batch counts excess >200 in skipped & list_jobs_snapshot respects byte budget
            ytdlp_host.JOBS.clear()
            with open(ytdlp_host.JOBS_STATE_PATH, "w", encoding="utf-8") as f:
                f.write("[]")
            with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                long_q = "tok=" + ("a" * 2400)
                batch_urls = [f"https://example.com/v/{i}?{long_q}" for i in range(201)]
                b_res = ytdlp_host.handle_start_batch({"items": batch_urls})
                self.assertEqual(b_res["added"], 200)
                self.assertEqual(b_res["skipped"], 1)
                self.assertLessEqual(len(json.dumps(b_res["jobs"], ensure_ascii=False).encode("utf-8")), 900_000)
            ytdlp_host.JOBS.clear()
            ytdlp_host.JOB_QUEUE.clear()
            with open(ytdlp_host.JOBS_STATE_PATH, "w", encoding="utf-8") as _f:
                _f.write("[]")

            # 17. _open_in_explorer & handle_open_folder handle spaces/commas/Unicode without /select,<path> bug
            sp_dir = os.path.join(temp_dl, "folder with space")
            os.makedirs(sp_dir, exist_ok=True)
            sp_file = os.path.join(sp_dir, "TAN LÀM, BẬT NHẠC ⧸ test.mp4")
            with open(sp_file, "wb") as f:
                f.write(b"ok")

            with mock.patch.object(ytdlp_host.sys, "platform", "win32"):
                with mock.patch.object(ytdlp_host, "_select_file_win32", return_value=True) as m_sel:
                    opened = ytdlp_host._open_in_explorer(sp_file, temp_dl)
                    self.assertEqual(opened, os.path.normpath(sp_file))
                    m_sel.assert_called_once_with(os.path.normpath(sp_file))

                with mock.patch.object(ytdlp_host, "_select_file_win32", return_value=False):
                    with mock.patch("subprocess.Popen") as m_popen:
                        ytdlp_host._open_in_explorer(sp_file, temp_dl)
                        m_popen.assert_called_once()
                        args = m_popen.call_args[0][0]
                        self.assertEqual(args, ["explorer.exe", "/select,", os.path.normpath(sp_file)])

            with mock.patch.object(ytdlp_host.sys, "platform", "darwin"):
                with mock.patch("subprocess.Popen") as m_mac_popen:
                    opened_mac = ytdlp_host._open_in_explorer(sp_file, temp_dl)
                    self.assertEqual(opened_mac, os.path.normpath(sp_file))
                    m_mac_popen.assert_called_once()
                    self.assertEqual(m_mac_popen.call_args[0][0], ["open", "-R", os.path.normpath(sp_file)])

            ytdlp_host.JOBS["open1"] = {
                "id": "open1",
                "status": "completed",
                "download_dir": sp_dir,
                "final_file": os.path.join(sp_dir, "moved_away.mp4"),
                "created_at": 1.0,
            }
            with mock.patch.object(ytdlp_host.sys, "platform", "win32"):
                with mock.patch.object(ytdlp_host.os, "startfile", create=True) as m_start:
                    res_open = ytdlp_host.handle_open_folder({"job_id": "open1"})
                    self.assertEqual(res_open["path"], os.path.normpath(sp_dir))
                    m_start.assert_called_once_with(os.path.normpath(sp_dir))

            # 18. show_media_button boolean coercion in _apply_settings_dict
            with mock.patch.object(ytdlp_host, "_schedule_queue"):
                self.assertFalse(ytdlp_host._apply_settings_dict({"show_media_button": "false"})["show_media_button"])
                self.assertTrue(ytdlp_host._apply_settings_dict({"show_media_button": "true"})["show_media_button"])

            # 19. direct_media preset & custom_title filename template
            dm_cmd = ytdlp_host._build_download_args(
                tools={"yt_dlp": "yt-dlp.exe", "aria2c": None, "ffmpeg": None, "node": None},
                url="https://cdn.example.com/u3d5wab2f5.mp3",
                preset="direct_media",
                format_id=None,
                merge_audio=False,
                download_dir=temp_dl,
                use_aria2c=False,
                embed_subs=False,
                custom_title="Như Một Người Rưng - OSAD",
            )
            self.assertEqual(dm_cmd[dm_cmd.index("-f") + 1], "b/bv*+ba/ba/bv*")
            self.assertTrue(dm_cmd[dm_cmd.index("-o") + 1].endswith("Như Một Người Rưng - OSAD.%(ext)s"))

            # 20. _download_worker falls back to fallback_url when yt-dlp says Unsupported URL
            ytdlp_host.JOBS.clear()
            ytdlp_host.JOB_QUEUE.clear()
            with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                fb_job = ytdlp_host.handle_start_download({
                    "url": "https://www.nhaccuatui.com/song/utXSBhTqw0Jk",
                    "title": "Như Một Người Rưng",
                    "preset": "best_mp4",
                    "download_dir": temp_dl,
                    "fallback_url": "https://cdn.example.com/u3d5wab2f5.mp3",
                    "fallback_referer": "https://www.nhaccuatui.com/song/utXSBhTqw0Jk",
                    "fallback_is_audio": True,
                })["job"]
            fb_id = fb_job["id"]
            seen_cmds = []

            def fake_run_attempt(_jid, job_obj, cmd_list, _env):
                seen_cmds.append(cmd_list)
                if len(seen_cmds) == 1:
                    return 1, "ERROR: Unsupported URL: https://www.nhaccuatui.com/song/utXSBhTqw0Jk"
                stage_d = job_obj.get("stage_dir") or temp_dl
                out_mp3 = os.path.join(stage_d, "Như Một Người Rưng.mp3")
                with open(out_mp3, "wb") as f:
                    f.write(b"ID3test")
                job_obj["final_file"] = out_mp3
                return 0, ""

            with mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp.exe", "aria2c": None, "ffmpeg": None, "node": None}):
                with mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_run_attempt):
                    with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                        ytdlp_host._download_worker(fb_id, None)
            self.assertEqual(len(seen_cmds), 2)
            self.assertEqual(seen_cmds[1][-1], "https://cdn.example.com/u3d5wab2f5.mp3")
            self.assertEqual(ytdlp_host.JOBS[fb_id]["status"], "completed")
            self.assertEqual(ytdlp_host.JOBS[fb_id]["filename"], "Như Một Người Rưng.mp3")

            # 21. handle_send_to_idm falls back to direct fallback_url when yt-dlp rejects Unsupported URL
            with mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp.exe", "idm": "IDMan.exe", "node": None, "ffmpeg": None}):
                with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="", stderr="ERROR: Unsupported URL:")):
                    idm_fb = ytdlp_host.handle_send_to_idm({
                        "url": "https://www.nhaccuatui.com/song/utXSBhTqw0Jk",
                        "title": "Như Một Người Rưng",
                        "mode": "audio",
                        "download_dir": temp_dl,
                        "fallback_url": "https://cdn.example.com/u3d5wab2f5.mp3",
                        "dry_run": True,
                    })
            self.assertEqual(idm_fb["direct_url"], "https://cdn.example.com/u3d5wab2f5.mp3")
            self.assertEqual(idm_fb["filename"], "Như Một Người Rưng.mp3")

            # 22. _redact_url keeps YouTube v/t but redacts t/sig on non-YouTube hosts
            yt_red = ytdlp_host._redact_url("https://www.youtube.com/watch?v=abc123&t=42&si=secret")
            self.assertIn("v=abc123", yt_red)
            self.assertIn("t=42", yt_red)
            self.assertNotIn("secret", yt_red)
            cdn_red = ytdlp_host._redact_url("https://cdn.example.com/track.mp3?t=tokSecret&sig=sigSecret")
            self.assertNotIn("tokSecret", cdn_red)
            self.assertNotIn("sigSecret", cdn_red)
            self.assertNotIn("tokUpper", ytdlp_host._redact_text_urls("ERR HTTPS://cdn.example.com/a.mp3?t=tokUpper"))
            pub_red = ytdlp_host._job_public_view({
                "id": "x2",
                "url": "https://cdn.example.com/v.mp4?token=pubSecret",
                "params": {"a": 1, "referer": "https://site.example.com/watch?sig=refPubSecret", "fallback_url": "https://cdn.example.com/fb.mp4?k=fbSecret"},
            })
            self.assertNotIn("pubSecret", pub_red["url"])
            self.assertNotIn("refPubSecret", pub_red["referer"])
            self.assertNotIn("fbSecret", pub_red["fallback_url"])

            # 23. Completed & failed jobs redact fallback_referer/fallback_url/errors cleanly
            ytdlp_host.JOBS.clear()
            ytdlp_host.JOB_QUEUE.clear()
            with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                err_job = ytdlp_host.handle_start_download({
                    "url": "https://cdn.example.com/signed.mp3?t=superSecretToken",
                    "title": "Signed Track",
                    "preset": "direct_media",
                    "download_dir": temp_dl,
                    "fallback_referer": "https://site.example.com/page?token=refSecret",
                })["job"]
            err_id = err_job["id"]
            with mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp.exe", "aria2c": None, "ffmpeg": None, "node": None}):
                with mock.patch.object(
                    ytdlp_host,
                    "_run_ytdlp_attempt",
                    return_value=(1, "ERROR: unable to download video data: https://cdn.example.com/signed.mp3?t=superSecretToken"),
                ):
                    with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                        ytdlp_host._download_worker(err_id, None)
            self.assertEqual(ytdlp_host.JOBS[err_id]["status"], "failed")
            self.assertNotIn("superSecretToken", ytdlp_host.JOBS[err_id]["error"])
            self.assertNotIn("superSecretToken", ytdlp_host.JOBS[err_id]["status_text"])

            with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                ok_job = ytdlp_host.handle_start_download({
                    "url": "https://www.nhaccuatui.com/song/utXSBhTqw0Jk",
                    "title": "Clean Ref Check",
                    "preset": "best_mp4",
                    "download_dir": temp_dl,
                    "fallback_url": "https://cdn.example.com/a.mp3?t=mediaSecret",
                    "fallback_referer": "https://www.nhaccuatui.com/song/utXSBhTqw0Jk?auth=refSecret",
                    "fallback_is_audio": True,
                    "force_duplicate": True,
                })["job"]
            ok_id = ok_job["id"]
            ok_calls = []

            def fake_ok_attempt(_jid, job_obj, _cmd_list, _env):
                ok_calls.append(1)
                if len(ok_calls) == 1:
                    return 1, "ERROR: Unsupported URL:"
                stage_d = job_obj.get("stage_dir") or temp_dl
                p = os.path.join(stage_d, "Clean Ref Check.mp3")
                with open(p, "wb") as f:
                    f.write(b"ID3")
                job_obj["final_file"] = p
                return 0, ""

            with mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp.exe", "aria2c": None, "ffmpeg": None, "node": None}):
                with mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_ok_attempt):
                    with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                        ytdlp_host._download_worker(ok_id, None)
            self.assertNotIn("mediaSecret", ytdlp_host.JOBS[ok_id]["params"]["fallback_url"])
            self.assertNotIn("refSecret", ytdlp_host.JOBS[ok_id]["params"]["fallback_referer"])
            ytdlp_host.JOBS.clear()
            ytdlp_host.JOB_QUEUE.clear()

            # 24. handle_send_to_idm enforces mode vs audio/video fallback
            with mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp.exe", "idm": "IDMan.exe", "node": None, "ffmpeg": None}):
                with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="", stderr="ERROR: Unsupported URL:")):
                    with self.assertRaises(RuntimeError):
                        ytdlp_host.handle_send_to_idm({
                            "url": "https://www.nhaccuatui.com/song/utXSBhTqw0Jk",
                            "title": "Như Một Người Rưng",
                            "mode": "progressive",
                            "download_dir": temp_dl,
                            "fallback_url": "https://cdn.example.com/u3d5wab2f5.mp3",
                            "fallback_is_audio": True,
                            "dry_run": True,
                        })
                    idm_auto = ytdlp_host.handle_send_to_idm({
                        "url": "https://www.nhaccuatui.com/song/utXSBhTqw0Jk",
                        "title": "Như Một Người Rưng",
                        "mode": "auto",
                        "download_dir": temp_dl,
                        "fallback_url": "https://cdn.example.com/u3d5wab2f5.mp3",
                        "fallback_is_audio": True,
                        "dry_run": True,
                    })
                    self.assertEqual(idm_auto["direct_url"], "https://cdn.example.com/u3d5wab2f5.mp3")
                    self.assertEqual(idm_auto["filename"], "Như Một Người Rưng.mp3")

            # 25. custom_title disambiguates distinct media URLs when skip/overwrite or multi-media
            c_args = dict(
                tools={"yt_dlp": "yt-dlp.exe", "aria2c": None, "ffmpeg": None, "node": None},
                preset="direct_media",
                format_id=None,
                merge_audio=False,
                download_dir=temp_dl,
                use_aria2c=False,
                embed_subs=False,
                conflict_policy="skip",
                custom_title="Same Page",
            )
            cmd_a = ytdlp_host._build_download_args(url="https://cdn.example.com/a.mp4?t=1", **c_args)
            cmd_a2 = ytdlp_host._build_download_args(url="https://cdn.example.com/a.mp4?t=2", **c_args)
            cmd_b = ytdlp_host._build_download_args(url="https://cdn.example.com/b.mp4?t=1", **c_args)
            cmd_q1 = ytdlp_host._build_download_args(url="https://cdn.example.com/play.mp4?asset=1&t=1", **c_args)
            cmd_q2 = ytdlp_host._build_download_args(url="https://cdn.example.com/play.mp4?asset=2&t=2", **c_args)
            out_a = cmd_a[cmd_a.index("-o") + 1]
            out_a2 = cmd_a2[cmd_a2.index("-o") + 1]
            out_b = cmd_b[cmd_b.index("-o") + 1]
            out_q1 = cmd_q1[cmd_q1.index("-o") + 1]
            out_q2 = cmd_q2[cmd_q2.index("-o") + 1]
            self.assertEqual(out_a, out_a2)
            self.assertNotEqual(out_a, out_b)
            self.assertNotEqual(out_q1, out_q2)

            # 26. parse_progress_line reports ffmpeg clip percentage, ETA, and intermediate extracting/postprocessing stages
            clip_job = {"status": "running", "stage": "starting", "progress": 0.0, "section_duration": 200.0}
            self.assertTrue(ytdlp_host.parse_progress_line("[youtube] kCup6vVXyOc: Downloading webpage", clip_job))
            self.assertEqual(clip_job["stage"], "extracting")
            self.assertEqual(clip_job["status_code"], "extracting")
            self.assertTrue(ytdlp_host.parse_progress_line("size=    2048KiB time=00:01:40.00 bitrate= 120.8kbits/s speed=20.0x elapsed=0:00:05.00", clip_job))
            self.assertEqual(clip_job["stage"], "clipping")
            self.assertEqual(clip_job["status_code"], "clipping")
            self.assertEqual(clip_job["status_args"]["cur"], "01:40")
            self.assertEqual(clip_job["status_args"]["tot"], "03:20")
            self.assertAlmostEqual(clip_job["progress"], 50.0, delta=0.5)
            self.assertEqual(clip_job["speed"], "20.0x")
            self.assertEqual(clip_job["eta"], "00:05")
            self.assertIn("Đang cắt đoạn 50.0%", clip_job["status_text"])
            self.assertTrue(ytdlp_host.parse_progress_line("[EmbedThumbnail] ffmpeg: Adding thumbnail", clip_job))
            self.assertEqual(clip_job["stage"], "postprocessing")
            self.assertEqual(clip_job["status_code"], "embed_thumb")

            # 27. Real ffmpeg Playlist Auto-Merge in exact order + safe stock deletion vs failure safety
            tools_real = ytdlp_host.discover_tools()
            ffmpeg_exe = tools_real.get("ffmpeg")
            if ffmpeg_exe:
                f1 = os.path.join(temp_dl, "part1.mp3")
                f2 = os.path.join(temp_dl, "part2.mp3")
                for fp, freq in ((f1, "440"), (f2, "660")):
                    subprocess.run(
                        [ffmpeg_exe, "-y", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=1.2", "-c:a", "libmp3lame", "-q:a", "4", fp],
                        check=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                ytdlp_host.JOBS.clear()
                ytdlp_host.JOB_QUEUE.clear()
                with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                    b_res = ytdlp_host.handle_start_batch({
                        "items": [
                            {"url": "https://www.youtube.com/watch?v=vidA1111111", "title": "Part 1"},
                            {"url": "https://www.youtube.com/watch?v=vidB2222222", "title": "Part 2"},
                        ],
                        "preset": "audio_mp3",
                        "download_dir": temp_dl,
                        "merge_playlist": True,
                        "delete_sources_after_merge": True,
                        "merge_title": "Test Playlist Merged",
                    })
                m_id = b_res["merge_job_id"]
                self.assertTrue(m_id)
                m_job = ytdlp_host.JOBS[m_id]
                c_ids = m_job["params"]["child_job_ids"]
                ytdlp_host.JOBS[c_ids[0]]["status"] = "completed"
                ytdlp_host.JOBS[c_ids[0]]["final_file"] = f1
                ytdlp_host.JOBS[c_ids[1]]["status"] = "completed"
                ytdlp_host.JOBS[c_ids[1]]["final_file"] = f2
                ytdlp_host.JOB_QUEUE.clear()
                with mock.patch.object(ytdlp_host, "_emit_job"):
                    tok = "test_merge_tok"
                    ytdlp_host.RUNNING_JOB_IDS.add(m_id)
                    ytdlp_host.WORKER_TOKENS[m_id] = tok
                    ytdlp_host._merge_worker(m_id, tok)
                self.assertEqual(ytdlp_host.JOBS[m_id]["status"], "completed", ytdlp_host.JOBS[m_id].get("error"))
                self.assertEqual(ytdlp_host.JOBS[m_id]["status_code"], "merge_done_deleted")
                self.assertEqual(ytdlp_host.JOBS[m_id]["status_args"], {"count": 2, "deleted": 2})
                merged_fp = ytdlp_host.JOBS[m_id]["final_file"]
                self.assertTrue(os.path.isfile(merged_fp))
                self.assertGreater(os.path.getsize(merged_fp), 1000)
                self.assertFalse(os.path.exists(f1))
                self.assertFalse(os.path.exists(f2))

                # Also verify _check_merge_group pauses without deleting when a child failed
                f3 = os.path.join(temp_dl, "part3_keep.mp3")
                subprocess.run(
                    [ffmpeg_exe, "-y", "-f", "lavfi", "-i", "sine=frequency=520:duration=1.0", "-c:a", "libmp3lame", "-q:a", "4", f3],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                ytdlp_host.JOBS.clear()
                ytdlp_host.JOB_QUEUE.clear()
                with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                    b2 = ytdlp_host.handle_start_batch({
                        "items": [
                            {"url": "https://www.youtube.com/watch?v=vidC3333333", "title": "Part 3"},
                            {"url": "https://www.youtube.com/watch?v=vidD4444444", "title": "Part 4"},
                        ],
                        "preset": "audio_mp3",
                        "download_dir": temp_dl,
                        "merge_playlist": True,
                        "delete_sources_after_merge": False,
                        "merge_title": "Keep Sources Test",
                    })
                m2_id = b2["merge_job_id"]
                c2_ids = ytdlp_host.JOBS[m2_id]["params"]["child_job_ids"]
                gid2 = ytdlp_host.JOBS[m2_id]["params"]["merge_group_id"]
                ytdlp_host.JOBS[c2_ids[0]]["status"] = "completed"
                ytdlp_host.JOBS[c2_ids[0]]["final_file"] = f3
                ytdlp_host.JOBS[c2_ids[1]]["status"] = "failed"
                with mock.patch.object(ytdlp_host, "_emit_job"):
                    ytdlp_host._check_merge_group(gid2)
                self.assertEqual(ytdlp_host.JOBS[m2_id]["status"], "paused")
                self.assertEqual(ytdlp_host.JOBS[m2_id]["status_code"], "waiting_batch_error")
                self.assertEqual(ytdlp_host.JOBS[m2_id]["status_args"], {"failed": 1, "total": 2, "done": 1})
                self.assertTrue(os.path.isfile(f3))
                ytdlp_host.JOBS.clear()
                ytdlp_host.JOB_QUEUE.clear()

                # 28. conflict_policy="skip" with existing destination preserves stock sources and calls _schedule_queue
                existing_out = os.path.join(temp_dl, "Existing Skip Merge.mp3")
                with open(existing_out, "wb") as f:
                    f.write(b"EXISTING_TARGET")
                s1 = os.path.join(temp_dl, "skip_src1.mp3")
                s2 = os.path.join(temp_dl, "skip_src2.mp3")
                for fp, freq in ((s1, "440"), (s2, "550")):
                    subprocess.run(
                        [ffmpeg_exe, "-y", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=0.8", "-c:a", "libmp3lame", "-q:a", "4", fp],
                        check=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                    b3 = ytdlp_host.handle_start_batch({
                        "items": [
                            {"url": "https://www.youtube.com/watch?v=vidE5555555", "title": "Skip 1"},
                            {"url": "https://www.youtube.com/watch?v=vidF6666666", "title": "Skip 2"},
                        ],
                        "preset": "audio_mp3",
                        "download_dir": temp_dl,
                        "merge_playlist": True,
                        "delete_sources_after_merge": True,
                        "merge_title": "Existing Skip Merge",
                        "conflict_policy": "skip",
                    })
                m3_id = b3["merge_job_id"]
                c3_ids = ytdlp_host.JOBS[m3_id]["params"]["child_job_ids"]
                ytdlp_host.JOBS[c3_ids[0]]["status"] = "completed"
                ytdlp_host.JOBS[c3_ids[0]]["final_file"] = s1
                ytdlp_host.JOBS[c3_ids[1]]["status"] = "completed"
                ytdlp_host.JOBS[c3_ids[1]]["final_file"] = s2
                ytdlp_host.JOB_QUEUE.clear()
                with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue") as m_sched:
                    tok3 = "test_skip_tok"
                    ytdlp_host.RUNNING_JOB_IDS.add(m3_id)
                    ytdlp_host.WORKER_TOKENS[m3_id] = tok3
                    ytdlp_host._merge_worker(m3_id, tok3)
                m_sched.assert_called_once()
                self.assertEqual(ytdlp_host.JOBS[m3_id]["status"], "failed")
                self.assertTrue(os.path.isfile(s1))
                self.assertTrue(os.path.isfile(s2))
                with open(existing_out, "rb") as f:
                    self.assertEqual(f.read(), b"EXISTING_TARGET")
                ytdlp_host.JOBS.clear()
                ytdlp_host.JOB_QUEUE.clear()

            # 29. _prune_jobs_list preserves all 200 completed children for both queued and failed merge jobs
            big_children = [
                {"id": f"bc_{i}", "status": "completed", "created_at": float(i), "final_file": f"p{i}.mp3", "params": {}}
                for i in range(200)
            ]
            for m_status in ("queued", "failed"):
                big_merge = {
                    "id": "bm_1",
                    "status": m_status,
                    "created_at": 201.0,
                    "params": {"is_merge_job": True, "child_job_ids": [f"bc_{i}" for i in range(200)]},
                }
                pruned = ytdlp_host._prune_jobs_list(big_children + [big_merge])
                self.assertEqual(len(pruned), 201, f"Missing protected children for merge status={m_status}")
        finally:
            ytdlp_host.JOBS.clear()
            ytdlp_host.JOBS.update(orig_jobs)
            ytdlp_host.JOB_QUEUE[:] = orig_queue
            ytdlp_host.RUNNING_JOB_IDS.clear()
            ytdlp_host.RUNNING_JOB_IDS.update(orig_running)
            ytdlp_host.WORKER_TOKENS.clear()
            ytdlp_host.WORKER_TOKENS.update(orig_tokens)
            ytdlp_host.PAUSED_JOBS.clear()
            ytdlp_host.CANCELLED_JOBS.clear()
            ytdlp_host.REMOVED_JOBS.clear()
            ytdlp_host.LOCALLY_DELETED_IDS.clear()
            ytdlp_host.LOCALLY_DELETED_IDS.update(orig_deleted_ids)
            ytdlp_host.LOCALLY_DELETED_REVS.clear()
            ytdlp_host.LOCALLY_DELETED_REVS.update(orig_deleted_revs)
            ytdlp_host.EPHEMERAL_COOKIES.clear()
            ytdlp_host.SETTINGS.clear()
            ytdlp_host.SETTINGS.update(orig_settings)
            shutil.rmtree(temp_dl, ignore_errors=True)
            if saved_jobs_backup is None:
                if os.path.exists(ytdlp_host.JOBS_STATE_PATH):
                    os.remove(ytdlp_host.JOBS_STATE_PATH)
            else:
                with open(ytdlp_host.JOBS_STATE_PATH, "wb") as f:
                    f.write(saved_jobs_backup)
            if saved_tomb_backup is None:
                if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
                    os.remove(ytdlp_host.JOBS_TOMBSTONES_PATH)
            else:
                with open(ytdlp_host.JOBS_TOMBSTONES_PATH, "wb") as f:
                    f.write(saved_tomb_backup)
            if saved_cfg_backup is None:
                if os.path.exists(ytdlp_host.CONFIG_PATH):
                    os.remove(ytdlp_host.CONFIG_PATH)
            else:
                with open(ytdlp_host.CONFIG_PATH, "wb") as f:
                    f.write(saved_cfg_backup)


class PlaybackSpeedTests(unittest.TestCase):
    def test_normalize_playback_speed(self):
        for raw in (None, "", 1.0, "1.0", 0.996, 1.004):
            with self.subTest(raw=raw):
                self.assertIsNone(ytdlp_host._normalize_playback_speed(raw))
        for raw, expected in ((0.25, 0.25), ("1.5", 1.5), (1.256, 1.26), (4.0, 4.0)):
            with self.subTest(raw=raw):
                self.assertEqual(ytdlp_host._normalize_playback_speed(raw), expected)
        for raw in (0.1, 5.0, "fast", float("nan"), float("inf"), []):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    ytdlp_host._normalize_playback_speed(raw)

    def test_format_speed_label(self):
        for speed, label in ((1.5, "1.5"), (2.0, "2"), (1.25, "1.25")):
            with self.subTest(speed=speed):
                self.assertEqual(ytdlp_host._format_speed_label(speed), label)

    def test_build_atempo_filter(self):
        cases = {
            0.25: "atempo=0.5,atempo=0.5",
            1.5: "atempo=1.5",
            3.0: "atempo=2.0,atempo=1.5",
            4.0: "atempo=2.0,atempo=2.0",
        }
        for speed, expected in cases.items():
            with self.subTest(speed=speed):
                self.assertEqual(ytdlp_host._build_atempo_filter(speed), expected)

    def test_batch_speed_applies_at_only_one_stage(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
        ):
            params = {
                "items": [
                    {"url": "https://example.com/1", "title": "First"},
                    {"url": "https://example.com/2", "title": "Second"},
                ],
                "download_dir": temp_dir,
                "playback_speed": "1.5",
            }
            ytdlp_host.handle_start_batch(params)
            for child in ytdlp_host.JOBS.values():
                self.assertEqual(child["params"]["playback_speed"], 1.5)
                self.assertTrue(child["title"].endswith(" [1.5x]"))

            ytdlp_host.JOBS.clear()
            result = ytdlp_host.handle_start_batch({**params, "merge_playlist": True})
            merge = ytdlp_host.JOBS[result["merge_job_id"]]
            self.assertEqual(merge["params"]["playback_speed"], 1.5)
            for child_id in merge["params"]["child_job_ids"]:
                self.assertNotIn("playback_speed", ytdlp_host.JOBS[child_id]["params"])
            with self.assertRaises(ValueError):
                ytdlp_host.handle_start_batch({**params, "playback_speed": 5.0})
            self.assertEqual(len(ytdlp_host.JOBS), 3)

    def test_resume_chapter_conversion_skips_completed_chapters(self):
        def download_chapters(_job_id, job, _cmd, _env):
            for filename in ("first.mp3", "second.mp3"):
                with open(os.path.join(job["stage_dir"], filename), "wb") as f:
                    f.write(b"chapter")
            return 0, ""

        should_pause = True

        def speed_chapter(source, speed, job_id, _token, _ffmpeg, log_fn=None):
            if os.path.basename(source) == "second.mp3" and should_pause:
                ytdlp_host.handle_pause_download(job_id)
                return "paused", "Speed conversion paused."
            output = ytdlp_host._speed_output_path(source, speed)
            os.rename(source, output)
            return "ok", output

        with (
            tempfile.TemporaryDirectory() as target_dir,
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": "ffmpeg"}),
            mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=download_chapters) as download,
            mock.patch.object(ytdlp_host, "_apply_speed_ffmpeg", side_effect=speed_chapter) as convert,
        ):
            job = ytdlp_host._create_queued_job({
                "url": TEST_YT_URL, "split_chapters": True,
                "download_dir": target_dir, "playback_speed": 1.5,
            })
            ytdlp_host._download_worker(job["id"])
            self.assertEqual(job["status"], "paused", job)
            self.assertCountEqual(os.listdir(job["stage_dir"]), ["first [1.5x].mp3", "second.mp3"])
            should_pause = False
            ytdlp_host.handle_resume_download(job["id"])
            ytdlp_host._download_worker(job["id"])
            self.assertEqual(job["status"], "completed", job)
            self.assertCountEqual(os.listdir(target_dir), ["first [1.5x].mp3", "second [1.5x].mp3"])
            self.assertTrue(os.path.isfile(job["final_file"]))
            download.assert_called_once()
            self.assertEqual(
                [os.path.basename(call.args[0]) for call in convert.call_args_list],
                ["first.mp3", "second.mp3", "second.mp3"],
            )

    def _check_speed_conversion(self, ext, fixture_args, *, has_video):
        tools = ytdlp_host.discover_tools()
        ffmpeg = tools["ffmpeg"]
        if not ffmpeg or not tools["ffprobe"]:
            self.skipTest("ffmpeg and ffprobe are required")
        job_id = "speed-test"
        token = "test-token"
        job = {"id": job_id, "status": "running"}
        with (
            tempfile.TemporaryDirectory() as stage,
            mock.patch.dict(ytdlp_host.JOBS, {job_id: job}),
            mock.patch.dict(ytdlp_host.WORKER_TOKENS, {job_id: token}),
            mock.patch.object(ytdlp_host, "_emit_job") as emit,
        ):
            source = os.path.join(stage, f"fixture{ext}")
            fixture = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", *fixture_args, source],
                capture_output=True, text=True, timeout=20, creationflags=ytdlp_host.CREATE_NO_WINDOW,
            )
            self.assertEqual(fixture.returncode, 0, fixture.stderr)
            status, output = ytdlp_host._apply_speed_ffmpeg(source, 1.5, job_id, token, ffmpeg)
            self.assertEqual(status, "ok", output)
            self.assertTrue(output.endswith(f" [1.5x]{ext}"), output)
            self.assertTrue(os.path.isfile(output))
            self.assertFalse(os.path.exists(source))
            self.assertNotIn(job_id, ytdlp_host.ACTIVE_PROCS)
            self.assertIn("speeding", [call.args[0]["status_code"] for call in emit.call_args_list])
            streams = ytdlp_host._probe_media_streams(output, ffmpeg)
            self.assertTrue(streams["has_audio"], streams)
            self.assertEqual(streams["has_video"], has_video, streams)
            self.assertIsNotNone(streams["duration"], streams)
            self.assertGreater(streams["duration"], 1.6, streams)
            self.assertLess(streams["duration"], 2.35, streams)

    def test_speed_audio_with_real_ffmpeg(self):
        self._check_speed_conversion(
            ".mp3", ["-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:a", "libmp3lame"],
            has_video=False,
        )

    def test_speed_video_and_audio_with_real_ffmpeg(self):
        self._check_speed_conversion(
            ".mp4",
            ["-f", "lavfi", "-i", "testsrc=size=160x120:rate=30:duration=3",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
            has_video=True,
        )

    def test_download_worker_reloads_job_after_speed_save(self):
        def fake_download(_job_id, job, _cmd, _env):
            with open(os.path.join(job["stage_dir"], "track.mp3"), "wb") as f:
                f.write(b"audio-bytes")
            return 0, ""

        def fake_speed(source, speed, _job_id, _token, _ffmpeg, log_fn=None):
            output = ytdlp_host._speed_output_path(source, speed)
            os.rename(source, output)
            return "ok", output

        def detaching_save_jobs():
            # Simulate an external save/reload mutating JOBS[id] to a fresh dict instance.
            for jid, data in list(ytdlp_host.JOBS.items()):
                ytdlp_host.JOBS[jid] = copy.deepcopy(data)

        with (
            tempfile.TemporaryDirectory() as target_dir,
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs", side_effect=detaching_save_jobs),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": "ffmpeg"}),
            mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_download),
            mock.patch.object(ytdlp_host, "_apply_speed_ffmpeg", side_effect=fake_speed),
        ):
            job = ytdlp_host._create_queued_job({
                "url": TEST_YT_URL,
                "preset": "audio_mp3",
                "download_dir": target_dir,
                "playback_speed": 1.5,
            })
            job_id = job["id"]
            ytdlp_host._download_worker(job_id)
            final_job = ytdlp_host.JOBS[job_id]
            self.assertEqual(final_job["status"], "completed", final_job)
            self.assertTrue(os.path.isfile(final_job["final_file"]), final_job)
            self.assertTrue(final_job["final_file"].endswith(" [1.5x].mp3"))

    def test_resume_partial_merge_preserves_allow_partial_merge_after_speed_pause(self):
        with (
            tempfile.TemporaryDirectory() as temp_dl,
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}),
        ):
            src1 = os.path.join(temp_dl, "part1.mp4")
            with open(src1, "wb") as f:
                f.write(b"part1-media")
            res = ytdlp_host.handle_start_batch({
                "items": [
                    {"url": "https://www.youtube.com/watch?v=vidA1111111", "title": "Part 1"},
                    {"url": "https://www.youtube.com/watch?v=vidB2222222", "title": "Part 2"},
                ],
                "preset": "best_mp4",
                "download_dir": temp_dl,
                "merge_playlist": True,
                "playback_speed": 2.0,
            })
            merge_id = res["merge_job_id"]
            merge_job = ytdlp_host.JOBS[merge_id]
            c_ids = merge_job["params"]["child_job_ids"]
            ytdlp_host.JOBS[c_ids[0]]["status"] = "completed"
            ytdlp_host.JOBS[c_ids[0]]["final_file"] = src1
            ytdlp_host.JOBS[c_ids[1]]["status"] = "failed"
            merge_job["status"] = "paused"
            merge_job["stage"] = "waiting_batch_error"

            pause_on_speed = True

            def fake_ffmpeg_step(_jid, cmd, _env):
                out_fp = cmd[-1]
                os.makedirs(os.path.dirname(out_fp), exist_ok=True)
                with open(out_fp, "wb") as mf:
                    mf.write(b"merged-raw")
                return 0

            def fake_speed_merge(source, speed, jid, _token, _ffmpeg, log_fn=None):
                if pause_on_speed:
                    ytdlp_host.handle_pause_download(jid)
                    return "paused", "Speed conversion paused."
                out = ytdlp_host._speed_output_path(source, speed)
                os.rename(source, out)
                return "ok", out

            probe_stub = {"video": ("h264", 160, 120, "yuv420p"), "audio": ("aac", 48000, 2)}
            spawned_merges = []

            class FakeThread:
                def __init__(self, target=None, args=(), daemon=None):
                    spawned_merges.append((target, args))

                def start(self):
                    pass

            with (
                mock.patch.object(ytdlp_host.threading, "Thread", side_effect=FakeThread),
                mock.patch.object(ytdlp_host, "_probe_concat_streams", return_value=probe_stub),
                mock.patch.object(ytdlp_host, "_run_ffmpeg_step", side_effect=fake_ffmpeg_step) as run_step,
                mock.patch.object(ytdlp_host, "_apply_speed_ffmpeg", side_effect=fake_speed_merge),
            ):
                ytdlp_host.handle_resume_download(merge_id)
                self.assertTrue(ytdlp_host.JOBS[merge_id]["params"].get("allow_partial_merge"))
                self.assertEqual(len(spawned_merges), 1)
                target1, args1 = spawned_merges[-1]
                target1(*args1)
                self.assertEqual(ytdlp_host.JOBS[merge_id]["status"], "paused", ytdlp_host.JOBS[merge_id])

                ytdlp_host.handle_resume_download(merge_id)
                self.assertTrue(ytdlp_host.JOBS[merge_id]["params"].get("allow_partial_merge"))
                self.assertEqual(len(spawned_merges), 2)

                pause_on_speed = False
                target2, args2 = spawned_merges[-1]
                target2(*args2)
            self.assertEqual(ytdlp_host.JOBS[merge_id]["status"], "completed", ytdlp_host.JOBS[merge_id])
            self.assertTrue(ytdlp_host.JOBS[merge_id]["final_file"].endswith(" [2x].mp4"))
            self.assertEqual(run_step.call_count, 1)

    def test_speed_delayed_audio_attached_pic_and_subtitles_with_real_ffmpeg(self):
        tools = ytdlp_host.discover_tools()
        ffmpeg = tools.get("ffmpeg")
        ffprobe = tools.get("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg and ffprobe are required")
        with (
            tempfile.TemporaryDirectory() as stage,
            mock.patch.dict(ytdlp_host.JOBS, {"sync-test": {"id": "sync-test", "status": "running"}}),
            mock.patch.dict(ytdlp_host.WORKER_TOKENS, {"sync-test": "sync-tok"}),
            mock.patch.object(ytdlp_host, "_emit_job"),
        ):
            srt = os.path.join(stage, "cap.srt")
            with open(srt, "w", encoding="utf-8") as f:
                f.write("1\n00:00:00,200 --> 00:00:02,000\nHello world\n")
            source = os.path.join(stage, "delayed_muxed.mp4")
            fixture = subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=160x120:rate=30:duration=3",
                    "-itsoffset", "1.0", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=0.04:r=25",
                    "-i", srt,
                    "-map", "0:v:0", "-map", "1:a:0", "-map", "2:v:0", "-map", "3:s:0",
                    "-c:v:0", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    "-c:v:1", "mjpeg", "-disposition:v:1", "attached_pic",
                    "-c:s", "mov_text",
                    source,
                ],
                capture_output=True, text=True, timeout=25, creationflags=ytdlp_host.CREATE_NO_WINDOW,
            )
            self.assertEqual(fixture.returncode, 0, fixture.stderr)
            status, output = ytdlp_host._apply_speed_ffmpeg(source, 2.0, "sync-test", "sync-tok", ffmpeg)
            self.assertEqual(status, "ok", output)
            probe = subprocess.run(
                [ffprobe, "-v", "error", "-show_streams", "-of", "json", output],
                capture_output=True, text=True, timeout=15, creationflags=ytdlp_host.CREATE_NO_WINDOW,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)
            streams = json.loads(probe.stdout).get("streams", [])
            main_videos = [s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
            cover_pics = [s for s in streams if s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic")]
            audios = [s for s in streams if s.get("codec_type") == "audio"]
            subs = [s for s in streams if s.get("codec_type") == "subtitle"]
            self.assertEqual(len(main_videos), 1, streams)
            self.assertGreater(float(main_videos[0].get("duration", 0.0)), 1.2, main_videos[0])
            self.assertLess(float(main_videos[0].get("duration", 99.0)), 1.8, main_videos[0])
            self.assertEqual(len(cover_pics), 1, streams)
            self.assertEqual(len(audios), 1, streams)
            self.assertEqual(len(subs), 1, streams)
            audio_start = float(audios[0].get("start_time", 0.0))
            self.assertGreater(audio_start, 0.35, audios[0])
            self.assertLess(audio_start, 0.70, audios[0])
            pkt_probe = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "s", "-show_packets", "-of", "json", output],
                capture_output=True, text=True, timeout=15, creationflags=ytdlp_host.CREATE_NO_WINDOW,
            )
            self.assertEqual(pkt_probe.returncode, 0, pkt_probe.stderr)
            cue_pkts = [p for p in json.loads(pkt_probe.stdout).get("packets", []) if int(p.get("size", 0)) > 2]
            self.assertTrue(cue_pkts, pkt_probe.stdout)
            cue_pts = float(cue_pkts[0].get("pts_time", 99.0))
            self.assertGreaterEqual(cue_pts, 0.05, cue_pkts[0])
            self.assertLessEqual(cue_pts, 0.15, cue_pkts[0])

    def test_batch_auto_numbering_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmpl = ytdlp_host._resolve_output_template(tmp, "title", filename_prefix="01 - ")
            self.assertEqual(os.path.basename(tmpl), "01 - %(title).120B [%(id)s].%(ext)s")

            args = ytdlp_host._build_download_args(
                tools={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": None, "node": None},
                url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                preset="best_mp4",
                format_id=None,
                merge_audio=True,
                download_dir=tmp,
                use_aria2c=False,
                embed_subs=True,
                filename_prefix="01 - ",
                save_subs_file=True,
            )
            self.assertIn(os.path.basename(tmpl), args)
            self.assertIn("--write-subs", args)
            self.assertIn("--write-auto-subs", args)
            self.assertIn("--convert-subs", args)
            self.assertIn("srt", args)
            self.assertNotIn("--embed-subs", args)

            items_small = [
                {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "title": "Track A"},
                {"url": "https://www.youtube.com/watch?v=oHg5SJYRHA0", "title": "Track B"},
            ]
            items_100 = [
                {"url": f"https://www.youtube.com/watch?v=vid{i:08d}", "title": f"Track {i}"}
                for i in range(1, 101)
            ]

            created_all = []
            with mock.patch.object(ytdlp_host, "_schedule_queue"), \
                 mock.patch.object(ytdlp_host, "save_jobs"), \
                 mock.patch.object(ytdlp_host, "_emit_job"):
                try:
                    pre = set(ytdlp_host.JOBS.keys())
                    ytdlp_host.handle_start_batch({
                        "items": items_small,
                        "download_dir": tmp,
                        "number_playlist": True,
                        "merge_playlist": False,
                    })
                    ids_num = [jid for jid in ytdlp_host.JOBS.keys() if jid not in pre]
                    created_all.extend(ids_num)
                    by_idx_num = {
                        ytdlp_host.JOBS[jid]["params"]["batch_index"]: ytdlp_host.JOBS[jid]["params"].get("filename_prefix")
                        for jid in ids_num
                    }
                    self.assertEqual(by_idx_num[1], "01 - ")
                    self.assertEqual(by_idx_num[2], "02 - ")

                    pre = set(ytdlp_host.JOBS.keys())
                    ytdlp_host.handle_start_batch({
                        "items": items_100,
                        "download_dir": tmp,
                        "number_playlist": True,
                        "merge_playlist": False,
                    })
                    ids_pad3 = [jid for jid in ytdlp_host.JOBS.keys() if jid not in pre]
                    created_all.extend(ids_pad3)
                    by_idx_100 = {
                        ytdlp_host.JOBS[jid]["params"]["batch_index"]: ytdlp_host.JOBS[jid]["params"].get("filename_prefix")
                        for jid in ids_pad3
                    }
                    self.assertEqual(by_idx_100[1], "001 - ")
                    self.assertEqual(by_idx_100[100], "100 - ")

                    pre = set(ytdlp_host.JOBS.keys())
                    ytdlp_host.handle_start_batch({
                        "items": items_small,
                        "download_dir": tmp,
                        "number_playlist": False,
                        "merge_playlist": False,
                    })
                    ids_no_num = [jid for jid in ytdlp_host.JOBS.keys() if jid not in pre]
                    created_all.extend(ids_no_num)
                    self.assertFalse(ytdlp_host.JOBS[ids_no_num[0]]["params"].get("filename_prefix"))

                    pre = set(ytdlp_host.JOBS.keys())
                    res_merge = ytdlp_host.handle_start_batch({
                        "items": items_small,
                        "download_dir": tmp,
                        "number_playlist": True,
                        "merge_playlist": True,
                        "merge_title": "Course",
                    })
                    ids_merge = [jid for jid in ytdlp_host.JOBS.keys() if jid not in pre and not ytdlp_host.JOBS[jid]["params"].get("is_merge_job")]
                    created_all.extend([jid for jid in ytdlp_host.JOBS.keys() if jid not in pre])
                    if res_merge.get("merge_job_id") and res_merge["merge_job_id"] not in created_all:
                        created_all.append(res_merge["merge_job_id"])
                    self.assertFalse(ytdlp_host.JOBS[ids_merge[0]]["params"].get("filename_prefix"))
                finally:
                    with ytdlp_host.STATE_LOCK:
                        for jid in created_all:
                            ytdlp_host.JOBS.pop(jid, None)

    def test_sidecar_srt_export_and_speed_scaling(self):
        with tempfile.TemporaryDirectory() as tmp:
            target_dir = tmp
            stage_dir = os.path.join(target_dir, ".ytdlp_stage_test")
            os.makedirs(stage_dir, exist_ok=True)

            video_fp = os.path.join(stage_dir, "01 - Lesson [1.5x].mp4")
            with open(video_fp, "wb") as f:
                f.write(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)

            srt_fp = os.path.join(stage_dir, "01 - Lesson.vi.srt")
            with open(srt_fp, "w", encoding="utf-8", newline="\n") as f:
                f.write(
                    "1\n"
                    "00:00:03,000 --> 00:00:06,000\n"
                    "Xin chao\n\n"
                    "2\n"
                    "00:01:30,000 --> 00:01:33,000\n"
                    "Bai hoc so hai\n"
                )

            primary = ytdlp_host._finalize_staged_outputs(
                stage_dir,
                target_dir,
                "rename",
                False,
                video_fp,
                None,
                save_subs_file=True,
                playback_speed=1.5,
            )
            self.assertTrue(primary and primary.endswith("01 - Lesson [1.5x].mp4"), primary)
            expected_srt = os.path.join(target_dir, "01 - Lesson [1.5x].vi.srt")
            self.assertTrue(os.path.isfile(expected_srt), os.listdir(target_dir))
            with open(expected_srt, "r", encoding="utf-8") as f:
                scaled = f.read()
            self.assertIn("00:00:02,000 --> 00:00:04,000", scaled)
            self.assertIn("00:01:00,000 --> 00:01:02,000", scaled)

    def test_codex_business_hardening_regressions(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Overlapping cues remain independent at 2x
            srt_overlap = os.path.join(tmp, "overlap.srt")
            with open(srt_overlap, "w", encoding="utf-8") as f:
                f.write("1\n00:00:00,000 --> 00:00:10,000\nLine 1\n\n2\n00:00:04,000 --> 00:00:06,000\nLine 2\n")
            self.assertTrue(ytdlp_host._scale_srt_timestamps(srt_overlap, 2.0))
            with open(srt_overlap, "r", encoding="utf-8") as f:
                ov = f.read()
            self.assertIn("00:00:00,000 --> 00:00:05,000", ov)
            self.assertIn("00:00:02,000 --> 00:00:03,000", ov)

            # 2. Staging dir with only .srt/.jpg (no real media) must return None
            stage_only_sub = os.path.join(tmp, ".ytdlp_stage_nomedia")
            os.makedirs(stage_only_sub, exist_ok=True)
            with open(os.path.join(stage_only_sub, "only.srt"), "w", encoding="utf-8") as f:
                f.write("1\n00:00:00,000 --> 00:00:01,000\nHi\n")
            self.assertIsNone(ytdlp_host._finalize_staged_outputs(stage_only_sub, tmp, "rename", False, None, None))

            # 3. Skip conflict policy tracks created_output=False
            existing_fp = os.path.join(tmp, "existing.mp4")
            with open(existing_fp, "wb") as f:
                f.write(b"old-data")
            stage_skip = os.path.join(tmp, ".ytdlp_stage_skip")
            os.makedirs(stage_skip, exist_ok=True)
            staged_fp = os.path.join(stage_skip, "existing.mp4")
            with open(staged_fp, "wb") as f:
                f.write(b"new-data")
            meta = {}
            moved = ytdlp_host._finalize_staged_outputs(stage_skip, tmp, "skip", False, staged_fp, None, out_meta=meta)
            self.assertEqual(os.path.abspath(moved), os.path.abspath(existing_fp))
            self.assertFalse(meta.get("created_output"))

            # 4. Single valid playlist item with merge_playlist=True still preserves playback_speed
            with mock.patch.object(ytdlp_host, "_schedule_queue"), \
                 mock.patch.object(ytdlp_host, "save_jobs"), \
                 mock.patch.object(ytdlp_host, "_emit_job"):
                pre = set(ytdlp_host.JOBS.keys())
                res = ytdlp_host.handle_start_batch({
                    "items": [{"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "title": "Solo"}],
                    "download_dir": tmp,
                    "merge_playlist": True,
                    "playback_speed": 1.5,
                })
                new_ids = [k for k in ytdlp_host.JOBS.keys() if k not in pre]
                try:
                    self.assertIsNone(res.get("merge_job_id"))
                    self.assertEqual(len(new_ids), 1)
                    self.assertEqual(ytdlp_host.JOBS[new_ids[0]]["params"].get("playback_speed"), 1.5)
                finally:
                    with ytdlp_host.STATE_LOCK:
                        for jid in new_ids:
                            ytdlp_host.JOBS.pop(jid, None)

            # 5. Atomic skip publish: two simultaneous writers -> 1 wins, winner bytes preserved
            race_dest = os.path.join(tmp, "race_out")
            os.makedirs(race_dest, exist_ok=True)
            w1_src = os.path.join(tmp, "w1.mp4")
            w2_src = os.path.join(tmp, "w2.mp4")
            with open(w1_src, "wb") as f:
                f.write(b"first-writer")
            with open(w2_src, "wb") as f:
                f.write(b"second-writer")
            import threading
            barrier = threading.Barrier(2)
            race_results = []
            def race_pub(src_p, dest_name):
                stage_sub = os.path.join(tmp, f"st_{os.path.basename(src_p)}")
                os.makedirs(stage_sub, exist_ok=True)
                sp = os.path.join(stage_sub, dest_name)
                shutil.copy2(src_p, sp)
                barrier.wait()
                race_results.append((src_p, ytdlp_host._move_with_policy_detail(sp, race_dest, "skip")[1]))
            t1 = threading.Thread(target=race_pub, args=(w1_src, "shared.mp4"))
            t2 = threading.Thread(target=race_pub, args=(w2_src, "shared.mp4"))
            t1.start(); t2.start(); t1.join(); t2.join()
            self.assertEqual(sorted(r[1] for r in race_results), [False, True])

            # 6. Staging dir with only lesson.info.json must return None
            stage_json = os.path.join(tmp, ".ytdlp_stage_infojson")
            os.makedirs(stage_json, exist_ok=True)
            with open(os.path.join(stage_json, "lesson.info.json"), "w", encoding="utf-8") as f:
                f.write('{"id":"1"}')
            self.assertIsNone(ytdlp_host._finalize_staged_outputs(stage_json, tmp, "rename", False, None, None))

            # 7. SRT retry does not double-scale cues after a failed move
            stage_retry = os.path.join(tmp, ".ytdlp_stage_srt_retry")
            os.makedirs(stage_retry, exist_ok=True)
            vid_r = os.path.join(stage_retry, "vid.mp4")
            srt_r = os.path.join(stage_retry, "vid.en.srt")
            with open(vid_r, "wb") as f:
                f.write(b"video-data")
            with open(srt_r, "w", encoding="utf-8") as f:
                f.write("1\n00:00:08,000 --> 00:00:16,000\nCue\n")
            with mock.patch.object(ytdlp_host, "_move_with_policy_detail", side_effect=OSError("transient")):
                with self.assertRaises(OSError):
                    ytdlp_host._finalize_staged_outputs(
                        stage_retry, tmp, "rename", False, vid_r, None, save_subs_file=True, playback_speed=2.0
                    )
            moved_r = ytdlp_host._finalize_staged_outputs(
                stage_retry, tmp, "rename", False, vid_r, None, save_subs_file=True, playback_speed=2.0
            )
            self.assertTrue(moved_r)
            moved_srt_r = os.path.join(tmp, "vid [2x].en.srt")
            self.assertTrue(os.path.isfile(moved_srt_r))
            with open(moved_srt_r, "r", encoding="utf-8") as f:
                self.assertIn("00:00:04,000 --> 00:00:08,000", f.read())

            # 8. _supports_js_runtimes timeout/error returns False and is not cached as True
            ytdlp_host._JS_RUNTIME_SUPPORT_CACHE.pop("__fake_old_ytdlp__", None)
            with mock.patch("subprocess.run", side_effect=OSError("boom")):
                self.assertFalse(ytdlp_host._supports_js_runtimes("__fake_old_ytdlp__"))
                self.assertNotIn("__fake_old_ytdlp__", ytdlp_host._JS_RUNTIME_SUPPORT_CACHE)

            # 9. get_tool_status exposes platform & supports_idm
            st = ytdlp_host.get_tool_status()
            self.assertIn("platform", st)
            self.assertIn("supports_idm", st)

            # 10. _dedup_recent_dirs preserves trailing space (important on POSIX)
            spaced_dir = os.path.join(tmp, "Lessons ")
            self.assertEqual(ytdlp_host._dedup_recent_dirs([spaced_dir]), [os.path.abspath(spaced_dir)])

            # 11. Persistence error rolls back handle_start_download instead of returning ok
            with mock.patch.object(ytdlp_host, "save_jobs", side_effect=OSError("lock timeout")), \
                 mock.patch.object(ytdlp_host, "_schedule_queue") as m_sched:
                pre_ids = set(ytdlp_host.JOBS.keys())
                with self.assertRaises(OSError):
                    ytdlp_host.handle_start_download({"url": TEST_YT_URL, "download_dir": tmp})
                self.assertEqual(set(ytdlp_host.JOBS.keys()), pre_ids)
                m_sched.assert_not_called()

            # 12. Removing job at local rev=4 while disk has rev=5 does not resurrect in removal response
            saved_state_bak = None
            if os.path.exists(ytdlp_host.JOBS_STATE_PATH):
                with open(ytdlp_host.JOBS_STATE_PATH, "rb") as f:
                    saved_state_bak = f.read()
            saved_tomb_bak = None
            if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
                with open(ytdlp_host.JOBS_TOMBSTONES_PATH, "rb") as f:
                    saved_tomb_bak = f.read()
            orig_j = dict(ytdlp_host.JOBS)
            orig_del_ids = set(ytdlp_host.LOCALLY_DELETED_IDS)
            orig_del_revs = dict(ytdlp_host.LOCALLY_DELETED_REVS)
            orig_pend = set(ytdlp_host.PENDING_DELETE_IDS)
            try:
                ytdlp_host.JOBS.clear()
                ytdlp_host.LOCALLY_DELETED_IDS.clear()
                ytdlp_host.LOCALLY_DELETED_REVS.clear()
                ytdlp_host.PENDING_DELETE_IDS.clear()
                if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
                    os.remove(ytdlp_host.JOBS_TOMBSTONES_PATH)
                with open(ytdlp_host.JOBS_STATE_PATH, "w", encoding="utf-8") as f:
                    json.dump([{"id": "del_rev_race", "rev": 5, "status": "completed", "created_at": 1.0}], f)
                ytdlp_host.JOBS["del_rev_race"] = {"id": "del_rev_race", "rev": 4, "status": "completed", "created_at": 1.0}
                rm_res = ytdlp_host.handle_remove_job("del_rev_race")
                self.assertFalse(any(j.get("id") == "del_rev_race" for j in rm_res["jobs"]))
            finally:
                ytdlp_host.JOBS.clear(); ytdlp_host.JOBS.update(orig_j)
                ytdlp_host.LOCALLY_DELETED_IDS.clear(); ytdlp_host.LOCALLY_DELETED_IDS.update(orig_del_ids)
                ytdlp_host.LOCALLY_DELETED_REVS.clear(); ytdlp_host.LOCALLY_DELETED_REVS.update(orig_del_revs)
                ytdlp_host.PENDING_DELETE_IDS.clear(); ytdlp_host.PENDING_DELETE_IDS.update(orig_pend)
                ytdlp_host.REMOVED_JOBS.discard("del_rev_race")
                ytdlp_host.CANCELLED_JOBS.discard("del_rev_race")
                if saved_state_bak is None:
                    if os.path.exists(ytdlp_host.JOBS_STATE_PATH):
                        os.remove(ytdlp_host.JOBS_STATE_PATH)
                else:
                    with open(ytdlp_host.JOBS_STATE_PATH, "wb") as f:
                        f.write(saved_state_bak)
                if saved_tomb_bak is None:
                    if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
                        os.remove(ytdlp_host.JOBS_TOMBSTONES_PATH)
                else:
                    with open(ytdlp_host.JOBS_TOMBSTONES_PATH, "wb") as f:
                        f.write(saved_tomb_bak)

            # 13. Cross-host pause/cancel raises error instead of false ack
            ytdlp_host.JOBS["other_host_j"] = {"id": "other_host_j", "status": "running", "created_at": 1.0}
            try:
                with mock.patch.object(ytdlp_host, "_is_job_locked_by_another_host", return_value=True):
                    with self.assertRaises(RuntimeError):
                        ytdlp_host.handle_pause_download("other_host_j")
                    with self.assertRaises(RuntimeError):
                        ytdlp_host.handle_cancel_download("other_host_j")
            finally:
                ytdlp_host.JOBS.pop("other_host_j", None)


class QuickTimeCompatTests(unittest.TestCase):
    def test_build_download_args_prefers_h264_and_aac(self):
        tools = {"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": "ffmpeg", "node": None}
        for preset in ("best_mp4", "1080p", "720p"):
            cmd = ytdlp_host._build_download_args(
                tools=tools,
                url=TEST_YT_URL,
                preset=preset,
                format_id=None,
                merge_audio=True,
                download_dir=tempfile.gettempdir(),
                use_aria2c=False,
                embed_subs=False,
            )
            self.assertIn("-S", cmd, preset)
            sort_expr = cmd[cmd.index("-S") + 1]
            self.assertIn("vcodec:h264", sort_expr)
            self.assertIn("acodec:aac", sort_expr)
            self.assertLess(sort_expr.index("res"), sort_expr.index("vcodec:h264"))

        for preset in ("audio_mp3", "audio_m4a", "direct_media"):
            cmd = ytdlp_host._build_download_args(
                tools=tools,
                url=TEST_YT_URL,
                preset=preset,
                format_id=None,
                merge_audio=False,
                download_dir=tempfile.gettempdir(),
                use_aria2c=False,
                embed_subs=False,
            )
            self.assertNotIn("-S", cmd, preset)

        fmt_cmd = ytdlp_host._build_download_args(
            tools=tools,
            url=TEST_YT_URL,
            preset="best_mp4",
            format_id="137",
            merge_audio=True,
            download_dir=tempfile.gettempdir(),
            use_aria2c=False,
            embed_subs=False,
        )
        self.assertNotIn("-S", fmt_cmd)

    def test_build_subprocess_env_sets_ssl_cert_file_on_darwin(self):
        tools = {"yt_dlp": "/tmp/yt-dlp", "aria2c": None, "ffmpeg": None, "ffprobe": None, "node": None}
        with (
            mock.patch.object(ytdlp_host.sys, "platform", "darwin"),
            mock.patch.object(ytdlp_host.os.path, "isfile", side_effect=lambda p: p == "/etc/ssl/cert.pem"),
            mock.patch.dict(ytdlp_host.os.environ, {}, clear=True),
        ):
            env = ytdlp_host.build_subprocess_env(tools)
            self.assertEqual(env.get("SSL_CERT_FILE"), "/etc/ssl/cert.pem")

        with (
            mock.patch.object(ytdlp_host.sys, "platform", "darwin"),
            mock.patch.object(ytdlp_host.os.path, "isfile", return_value=True),
            mock.patch.dict(ytdlp_host.os.environ, {"SSL_CERT_FILE": "/custom/ca.pem"}, clear=True),
        ):
            env = ytdlp_host.build_subprocess_env(tools)
            self.assertEqual(env.get("SSL_CERT_FILE"), "/custom/ca.pem")

    def test_inspect_quicktime_mp4_compat_cases(self):
        cases = [
            (
                {
                    "format": {"duration": "12.5"},
                    "streams": [
                        {"index": 0, "codec_type": "video", "codec_name": "h264", "codec_tag_string": "avc1", "pix_fmt": "yuv420p", "width": 1920, "height": 1080, "disposition": {"attached_pic": 0}},
                        {"index": 1, "codec_type": "audio", "codec_name": "aac"},
                        {"index": 2, "codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
                    ],
                },
                (False, False, False),
            ),
            (
                {
                    "format": {"duration": "12.5"},
                    "streams": [
                        {"index": 0, "codec_type": "video", "codec_name": "h264", "codec_tag_string": "avc1", "pix_fmt": "yuv444p", "width": 1920, "height": 1080},
                        {"index": 1, "codec_type": "audio", "codec_name": "aac"},
                    ],
                },
                (True, True, False),
            ),
            (
                {
                    "format": {"duration": "12.5"},
                    "streams": [
                        {"index": 0, "codec_type": "video", "codec_name": "hevc", "codec_tag_string": "hvc1", "pix_fmt": "yuv420p10le", "width": 3840, "height": 2160},
                        {"index": 1, "codec_type": "audio", "codec_name": "aac"},
                    ],
                },
                (False, False, False),
            ),
            (
                {
                    "format": {"duration": "12.5"},
                    "streams": [
                        {"index": 0, "codec_type": "video", "codec_name": "hevc", "codec_tag_string": "hev1", "pix_fmt": "yuv420p", "width": 3840, "height": 2160},
                        {"index": 1, "codec_type": "audio", "codec_name": "aac"},
                    ],
                },
                (True, True, False),
            ),
            (
                {
                    "format": {"duration": "12.5"},
                    "streams": [
                        {"index": 0, "codec_type": "video", "codec_name": "vp9", "codec_tag_string": "vp09", "pix_fmt": "yuv420p", "width": 1920, "height": 1080},
                        {"index": 1, "codec_type": "audio", "codec_name": "aac"},
                    ],
                },
                (True, True, False),
            ),
            (
                {
                    "format": {"duration": "12.5"},
                    "streams": [
                        {"index": 0, "codec_type": "video", "codec_name": "av1", "codec_tag_string": "av01", "pix_fmt": "yuv420p10le", "width": 3840, "height": 2160},
                        {"index": 1, "codec_type": "audio", "codec_name": "opus"},
                    ],
                },
                (True, True, True),
            ),
            (
                {
                    "format": {"duration": "12.5"},
                    "streams": [
                        {"index": 0, "codec_type": "video", "codec_name": "h264", "codec_tag_string": "avc1", "pix_fmt": "yuv420p", "width": 1280, "height": 720},
                        {"index": 1, "codec_type": "audio", "codec_name": "opus"},
                    ],
                },
                (True, False, True),
            ),
        ]
        for payload, expected in cases:
            with mock.patch.object(ytdlp_host, "_read_ffprobe", return_value=payload):
                info = ytdlp_host._inspect_quicktime_mp4_compat("ffprobe", "dummy.mp4")
                self.assertEqual(
                    (info["needs_transcode"], info["needs_video"], info["needs_audio"]),
                    expected,
                    payload,
                )

    def test_real_ffmpeg_vp9_with_cover_and_odd_opus_to_quicktime_h264(self):
        tools = ytdlp_host.discover_tools()
        ffmpeg = tools.get("ffmpeg")
        ffprobe = tools.get("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe required for real QuickTime compat test")

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "log"),
        ):
            # 1. VP9 + AAC + mjpeg cover art (mirrors YouTube 616+140 with --embed-thumbnail)
            src_vp9 = os.path.join(tmp, "yt_vp9.mp4")
            cover_jpg = os.path.join(tmp, "cover.jpg")
            mk_cover = subprocess.run(
                [ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=blue:s=160x90:d=1", "-frames:v", "1", cover_jpg],
                capture_output=True, text=True, timeout=15, creationflags=ytdlp_host.CREATE_NO_WINDOW,
            )
            self.assertEqual(mk_cover.returncode, 0, mk_cover.stderr)
            mk_vp9 = subprocess.run(
                [
                    ffmpeg, "-y",
                    "-f", "lavfi", "-i", "testsrc=size=160x120:rate=24:duration=1",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-i", cover_jpg,
                    "-map", "0:v:0", "-map", "1:a:0", "-map", "2:v:0",
                    "-c:v:0", "libvpx-vp9", "-pix_fmt:v:0", "yuv420p",
                    "-c:a:0", "aac", "-b:a:0", "96k",
                    "-c:v:1", "mjpeg", "-disposition:v:1", "attached_pic",
                    src_vp9,
                ],
                capture_output=True, text=True, timeout=30, creationflags=ytdlp_host.CREATE_NO_WINDOW,
            )
            self.assertEqual(mk_vp9.returncode, 0, mk_vp9.stderr)

            ytdlp_host.JOBS["qt1"] = {"id": "qt1", "status": "running", "progress": 99.0, "rev": 1}
            st1, out1 = ytdlp_host._convert_mp4_quicktime_compat(src_vp9, "qt1", "tok1", ffmpeg)
            self.assertEqual(st1, "ok", out1)
            self.assertEqual(out1, src_vp9)

            probed = ytdlp_host._read_ffprobe(ffprobe, src_vp9)
            streams = probed.get("streams") or []
            main_v = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
            pics = [s for s in streams if s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic")]
            auds = [s for s in streams if s.get("codec_type") == "audio"]
            self.assertEqual(len(main_v), 1)
            self.assertEqual(main_v[0].get("codec_name"), "h264")
            self.assertEqual(main_v[0].get("codec_tag_string"), "avc1")
            self.assertEqual(main_v[0].get("pix_fmt"), "yuv420p")
            self.assertEqual(len(auds), 1)
            self.assertEqual(auds[0].get("codec_name"), "aac")
            self.assertEqual(len(pics), 1)

            # Second pass on already-compatible H.264+AAC must skip without re-encoding
            st2, _ = ytdlp_host._convert_mp4_quicktime_compat(src_vp9, "qt1", "tok1", ffmpeg)
            self.assertEqual(st2, "skipped")

            # 2. Odd dimensions + 10-bit + Opus audio
            src_odd = os.path.join(tmp, "odd_opus.mp4")
            mk_odd = subprocess.run(
                [
                    ffmpeg, "-y",
                    "-f", "lavfi", "-i", "testsrc=size=161x121:rate=24:duration=1",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-c:v", "libvpx-vp9", "-pix_fmt", "yuv420p10le",
                    "-c:a", "libopus", "-strict", "-2",
                    src_odd,
                ],
                capture_output=True, text=True, timeout=30, creationflags=ytdlp_host.CREATE_NO_WINDOW,
            )
            self.assertEqual(mk_odd.returncode, 0, mk_odd.stderr)
            st3, out3 = ytdlp_host._convert_mp4_quicktime_compat(src_odd, "qt1", "tok1", ffmpeg)
            self.assertEqual(st3, "ok", out3)
            info_after = ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, src_odd)
            self.assertFalse(info_after["needs_transcode"], info_after)
            self.assertEqual(info_after["vcodec"], "h264")
            self.assertEqual(info_after["acodec"], "aac")
            self.assertEqual((info_after["width"], info_after["height"]), (162, 122))

    def test_download_worker_compat_behavior_on_darwin(self):
        with (
            tempfile.TemporaryDirectory() as target_dir,
            mock.patch.object(ytdlp_host.sys, "platform", "darwin"),
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}),
        ):
            def fake_dl(_jid, job, _cmd, _env):
                fp = os.path.join(job["stage_dir"], "vid.mp4")
                with open(fp, "wb") as f:
                    f.write(b"fake-vp9-mp4")
                job["final_file"] = fp
                job["filename"] = "vid.mp4"
                return 0, ""

            with (
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_dl),
                mock.patch.object(ytdlp_host, "_ensure_quicktime_mp4_compat_batch", return_value=("ok", "")) as m_compat,
            ):
                job = ytdlp_host._create_queued_job({"url": TEST_YT_URL, "preset": "best_mp4", "download_dir": target_dir})
                ytdlp_host._download_worker(job["id"])
                self.assertEqual(ytdlp_host.JOBS[job["id"]]["status"], "completed")
                m_compat.assert_called_once()

            # Pre-existing skipped file with policy="skip" must NOT invoke compat conversion
            existing_fp = os.path.join(target_dir, "existing.mp4")
            with open(existing_fp, "wb") as f:
                f.write(b"preexisting-mp4")

            def fake_skip_dl(_jid, job, _cmd, _env):
                job["final_file"] = existing_fp
                job["filename"] = "existing.mp4"
                job["saw_already_exists"] = True
                return 0, ""

            with (
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_skip_dl),
                mock.patch.object(ytdlp_host, "_ensure_quicktime_mp4_compat_batch", return_value=("ok", "")) as m_compat_skip,
            ):
                job_skip = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "preset": "best_mp4",
                    "download_dir": target_dir,
                    "conflict_policy": "skip",
                })
                ytdlp_host._download_worker(job_skip["id"])
                self.assertEqual(ytdlp_host.JOBS[job_skip["id"]]["status"], "completed")
                m_compat_skip.assert_not_called()

    def test_ffmpeg_temp_restores_default_output_mode_and_empty_failed_stage_cleaned(self):
        if os.name == "nt" or ytdlp_host.DEFAULT_OUTPUT_FILE_MODE is None:
            return
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
        ):
            class FakeProc:
                def __init__(self, out_path):
                    self.stdout = None
                    self._out_path = out_path
                def poll(self):
                    return 0
                def wait(self):
                    with open(self._out_path, "wb") as f:
                        f.write(b"mp4-bytes")
                    return 0

            with (
                mock.patch.object(ytdlp_host.subprocess, "Popen", side_effect=lambda cmd, **_kw: FakeProc(cmd[-1])),
                mock.patch.object(ytdlp_host, "_iter_process_lines", return_value=["progress=end"]),
                mock.patch.object(ytdlp_host, "_job_stop_reason", return_value=None),
            ):
                status, res = ytdlp_host._run_ffmpeg_progress_to_temp(
                    job_id="mode_job",
                    my_token="tok",
                    ffmpeg_cmd=["ffmpeg"],
                    muxer="mp4",
                    dest_dir=tmpdir,
                    temp_prefix=".ytdlp_mode_",
                    on_progress=lambda *_a: None,
                )
            self.assertEqual(status, "ok", res)
            self.assertEqual(stat.S_IMODE(os.stat(res).st_mode), ytdlp_host.DEFAULT_OUTPUT_FILE_MODE)

            target_dir = os.path.join(tmpdir, "dl")
            os.makedirs(target_dir, exist_ok=True)
            with (
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": "ffmpeg", "ffprobe": "ffprobe", "node": None}),
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", return_value=(1, "ERROR: Unsupported URL: https://example.com/v")),
            ):
                fail_job = ytdlp_host._create_queued_job({"url": "https://example.com/v", "preset": "best_mp4", "download_dir": target_dir})
                ytdlp_host._download_worker(fail_job["id"])
                self.assertEqual(ytdlp_host.JOBS[fail_job["id"]]["status"], "failed")
                stage_dirs = [n for n in os.listdir(target_dir) if n.startswith(".ytdlp_stage_")]
                self.assertEqual(stage_dirs, [])

            def fake_partial_fail(_jid, job, _cmd, _env):
                with open(os.path.join(job["stage_dir"], "partial.mp4.part"), "wb") as f:
                    f.write(b"part")
                return 1, "ERROR: network dropped"

            with (
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": "ffmpeg", "ffprobe": "ffprobe", "node": None}),
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_partial_fail),
            ):
                part_job = ytdlp_host._create_queued_job({"url": "https://example.com/p", "preset": "best_mp4", "download_dir": target_dir})
                ytdlp_host._download_worker(part_job["id"])
                self.assertEqual(ytdlp_host.JOBS[part_job["id"]]["status"], "failed")
                self.assertTrue(os.path.isdir(ytdlp_host.JOBS[part_job["id"]]["stage_dir"]))

    def test_real_ffmpeg_10bit_odd_dimensions_with_attached_pic_preserves_cover_art(self):
        ffmpeg = ytdlp_host._find_exe(["ffmpeg"])
        ffprobe = ytdlp_host._find_exe(["ffprobe"])
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe required for 10-bit odd-dimension + attached_pic QuickTime test")

        with tempfile.TemporaryDirectory(prefix="ytdlp_qt_10bit_pic_") as tmp:
            cover_jpg = os.path.join(tmp, "cover.jpg")
            src_mp4 = os.path.join(tmp, "odd_10bit_cover.mp4")
            subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=orange:s=64x64:d=1",
                    "-frames:v", "1", cover_jpg,
                ],
                check=True,
                capture_output=True,
            )
            # Create odd-dimension (161x91) 10-bit H.264 video + AAC audio + attached_pic cover art
            subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=size=161x91:rate=24:duration=0.6",
                    "-f", "lavfi", "-i", "sine=f=440:r=48000:duration=0.6",
                    "-i", cover_jpg,
                    "-map", "0:v:0", "-map", "1:a:0", "-map", "2:v:0",
                    "-c:v:0", "libx264", "-pix_fmt:v:0", "yuv444p10le",
                    "-c:a", "aac",
                    "-c:v:1", "copy", "-disposition:v:1", "attached_pic",
                    src_mp4,
                ],
                check=True,
                capture_output=True,
            )
            info = ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, src_mp4)
            self.assertTrue(info["needs_transcode"], info)
            self.assertTrue(info["needs_video"], info)
            self.assertTrue(info["attached_pic_indices"], info)
            self.assertEqual(info["width"], 161)
            self.assertEqual(info["height"], 91)

            cmds = ytdlp_host._build_quicktime_compat_cmds(ffmpeg, src_mp4, info)
            self.assertTrue(cmds)
            for cmd in cmds:
                self.assertIn("-filter:v:0", cmd)
                self.assertNotIn("-vf", cmd)

            with (
                mock.patch.dict(ytdlp_host.JOBS, {"qt_10bit": {"id": "qt_10bit", "status": "running", "rev": 1}}, clear=False),
                mock.patch.object(ytdlp_host, "WORKER_TOKENS", {"qt_10bit": "tok_qt10"}),
                mock.patch.object(ytdlp_host, "_emit_job"),
                mock.patch.object(ytdlp_host, "_get_hw_h264_encoder_candidates", return_value=[]),
            ):
                status, res = ytdlp_host._convert_mp4_quicktime_compat(src_mp4, "qt_10bit", "tok_qt10", ffmpeg)
            self.assertEqual(status, "ok", res)

            after = ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, src_mp4)
            self.assertFalse(after["needs_transcode"], after)
            self.assertEqual(after["vcodec"], "h264")
            self.assertEqual(after["pix_fmt"], "yuv420p")
            self.assertEqual(after["width"] % 2, 0)
            self.assertEqual(after["height"] % 2, 0)
            self.assertTrue(after["attached_pic_indices"], f"Expected attached_pic cover art preserved: {after}")

    def test_probe_concat_streams_checks_quicktime_video_compat(self):
        hev1_probe = {
            "streams": [
                {"codec_type": "video", "codec_name": "hevc", "codec_tag_string": "hev1", "pix_fmt": "yuv420p", "width": 1920, "height": 1080},
                {"codec_type": "audio", "codec_name": "aac", "sample_rate": "44100", "channels": 2},
            ]
        }
        h264_probe = {
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "codec_tag_string": "avc1", "pix_fmt": "yuv420p", "width": 1920, "height": 1080},
                {"codec_type": "audio", "codec_name": "aac", "sample_rate": "44100", "channels": 2},
            ]
        }
        with mock.patch.object(ytdlp_host, "_read_ffprobe", return_value=hev1_probe):
            res = ytdlp_host._probe_concat_streams("ffprobe", "/tmp/a.mp4")
        self.assertFalse(res["video_qt_ok"])
        self.assertEqual(res["video"], ("hevc", 1920, 1080))
        with mock.patch.object(ytdlp_host, "_read_ffprobe", return_value=h264_probe):
            res_ok = ytdlp_host._probe_concat_streams("ffprobe", "/tmp/b.mp4")
        self.assertTrue(res_ok["video_qt_ok"])
        self.assertTrue(ytdlp_host._is_quicktime_compat_video_stream("hevc", "hvc1", "yuv420p"))
        self.assertFalse(ytdlp_host._is_quicktime_compat_video_stream("h264", "avc1", "yuv444p"))

    def test_probe_formats_fallbacks_to_stream_and_direct_detected_media(self):
        page_url = "https://audioma.vn/truyen/test_audio/"
        m3u8_url = "https://cdn.example.com/live/master.m3u8"
        calls = []

        def fake_probe(_tools, _env, target_url, _cookie, *, referer=None, flat_playlist=False, timeout=45):
            calls.append((target_url, referer, flat_playlist))
            if target_url == page_url:
                raise RuntimeError(f"ERROR: Unsupported URL: {page_url}")
            return {
                "title": "HLS Stream",
                "formats": [
                    {"format_id": "hls-720", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 720, "fps": 30, "protocol": "m3u8_native", "tbr": 1500}
                ],
            }

        with (
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None}),
            mock.patch.object(ytdlp_host, "_run_ytdlp_probe_json", side_effect=fake_probe),
        ):
            res = ytdlp_host.handle_probe_formats(
                page_url,
                fallback_urls=[{"url": m3u8_url, "ext": "M3U8", "is_stream": True}],
                referer=page_url,
            )
        self.assertTrue(res["fallback_used"])
        self.assertEqual(res["resolved_url"], m3u8_url)
        self.assertEqual(len(res["video_formats"]), 1)
        self.assertEqual(res["video_formats"][0]["target_url"], m3u8_url)
        self.assertEqual(calls[1][1], page_url)

        def fail_probe(*_a, **_kw):
            raise RuntimeError(f"ERROR: Unsupported URL: {page_url}")

        with (
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None}),
            mock.patch.object(ytdlp_host, "_run_ytdlp_probe_json", side_effect=fail_probe),
        ):
            res_direct = ytdlp_host.handle_probe_formats(
                page_url,
                fallback_urls=[{"url": "https://cdn.example.com/ep3.mp3", "ext": "MP3", "is_audio": True, "size": 1024000, "title": "Tap 3"}],
                referer=page_url,
            )
        self.assertTrue(res_direct["fallback_used"])
        self.assertEqual(len(res_direct["audio_formats"]), 1)
        self.assertTrue(res_direct["audio_formats"][0]["is_direct_detected"])
        self.assertEqual(res_direct["audio_formats"][0]["label"], "Tap 3")

        with (
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None}),
            mock.patch.object(ytdlp_host, "_run_ytdlp_probe_json", side_effect=fail_probe),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                ytdlp_host.handle_probe_formats(page_url)
        self.assertIn("Formats", str(ctx.exception))

    def test_probe_playlist_fallbacks_to_detected_items_and_batch_forwards_referer(self):
        page_url = "https://www.nhaccuatui.com/playlist/CpDA8t9Evb4E"

        def fail_probe(*_a, **_kw):
            raise RuntimeError(f"ERROR: Unsupported URL: {page_url}")

        with (
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None}),
            mock.patch.object(ytdlp_host, "_run_ytdlp_probe_json", side_effect=fail_probe),
        ):
            pl = ytdlp_host.handle_probe_playlist(
                page_url,
                fallback_items=[
                    {"url": "https://stream.nct.vn/a.mp3", "title": "Bai 1", "is_audio": True, "ext": "MP3"},
                    {"url": "https://stream.nct.vn/a.mp3", "title": "Dup"},
                    {"url": "https://stream.nct.vn/b.mp3", "title": "Bai 2", "is_audio": True, "ext": "MP3"},
                ],
                referer=page_url,
            )
        self.assertTrue(pl["is_playlist"])
        self.assertEqual(pl["source"], "detected")
        self.assertEqual(pl["count"], 2)
        self.assertEqual([e["title"] for e in pl["entries"]], ["Bai 1", "Bai 2"])
        self.assertTrue(all(e["use_title_filename"] for e in pl["entries"]))

        with (
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
        ):
            batch_res = ytdlp_host.handle_start_batch({
                "items": pl["entries"],
                "preset": "audio_mp3",
                "referer": page_url,
                "playlist_url": page_url,
            })
            self.assertEqual(batch_res["added"], 2)
            seen_titles = set()
            for jb in batch_res["jobs"]:
                stored = ytdlp_host.JOBS[jb["id"]]["params"]
                self.assertEqual(stored["referer"], page_url)
                seen_titles.add(stored["custom_title"])
            self.assertEqual(seen_titles, {"Bai 1", "Bai 2"})

    def test_probe_playlist_resolves_non_youtube_relative_urls_and_preserves_youtube_ids(self):
        non_yt_page = "https://audioma.vn/truyen/test-story/"
        non_yt_info = {
            "title": "Test Story",
            "extractor_key": "Generic",
            "webpage_url": non_yt_page,
            "entries": [
                {"id": "chapter6", "url": "/track/6", "title": "Tap 6"},
                {"id": "chapter7", "url": "//cdn.audioma.vn/ep7.mp3", "title": "Tap 7"},
            ],
        }
        with (
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None}),
            mock.patch.object(ytdlp_host, "_run_ytdlp_probe_json", return_value=non_yt_info),
        ):
            res = ytdlp_host.handle_probe_playlist(non_yt_page)
        self.assertEqual(res["entries"][0]["url"], "https://audioma.vn/track/6")
        self.assertEqual(res["entries"][1]["url"], "https://cdn.audioma.vn/ep7.mp3")
        self.assertFalse(any("youtube.com" in e["url"] for e in res["entries"]))

        yt_page = "https://www.youtube.com/playlist?list=PL123"
        yt_info = {
            "title": "YT List",
            "extractor_key": "YoutubeTab",
            "entries": [{"id": "dQw4w9WgXcQ", "url": "dQw4w9WgXcQ", "title": "Song"}],
        }
        with (
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None}),
            mock.patch.object(ytdlp_host, "_run_ytdlp_probe_json", return_value=yt_info),
        ):
            yt_res = ytdlp_host.handle_probe_playlist(yt_page)
        self.assertEqual(yt_res["entries"][0]["url"], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_direct_detected_formats_mpd_protocol_and_unknown_video_audio(self):
        page_url = "https://video.example.com/watch/1"
        cands = ytdlp_host._normalize_fallback_candidates(
            [
                {"url": "https://cdn.example.com/dash/manifest.mpd", "ext": "MPD", "is_stream": True},
                {"url": "https://cdn.example.com/very-long-audiobook-series-title-part-06.mp4", "ext": "MP4"},
                {"url": "https://cdn.example.com/track.mp3", "ext": "MP3", "is_audio": True},
            ],
            page_url,
        )
        out = ytdlp_host._build_direct_detected_formats(cands, page_url, page_url)
        by_ext = {f["ext"]: f for f in out["video_formats"]}
        self.assertEqual(by_ext["mpd"]["protocol"], "mpd")
        self.assertIsNone(by_ext["mpd"]["has_audio"])
        self.assertEqual(by_ext["mp4"]["protocol"], "https")
        self.assertIsNone(by_ext["mp4"]["has_audio"])
        self.assertIn("…", by_ext["mp4"]["label"])
        self.assertTrue(by_ext["mp4"]["label"].endswith("part-06.mp4"))
        self.assertTrue(out["audio_formats"][0]["has_audio"])

    def test_probe_formats_respects_shared_deadline_with_fallbacks(self):
        page_url = "https://site.example.com/v/1"
        timeouts_seen = []

        def fake_probe(_tools, _env, target_url, _cookie_file, referer=None, flat_playlist=False, timeout=45):
            timeouts_seen.append((target_url, timeout))
            raise RuntimeError("ERROR: Unsupported URL")

        with (
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None}),
            mock.patch.object(ytdlp_host, "_run_ytdlp_probe_json", side_effect=fake_probe),
        ):
            res = ytdlp_host.handle_probe_formats(
                page_url,
                fallback_urls=[
                    {"url": "https://cdn.example.com/master.m3u8", "is_stream": True, "ext": "M3U8"},
                ],
                referer=page_url,
            )
        self.assertTrue(res["fallback_used"])
        self.assertEqual(timeouts_seen[0][1], 18)
        self.assertLessEqual(timeouts_seen[1][1], 12)

    def test_audio_only_mp4_and_mp3_in_mp4_after_effects_compat(self):
        tools = ytdlp_host.discover_tools()
        ffmpeg = tools.get("ffmpeg")
        ffprobe = tools.get("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe required")

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "log"),
        ):
            # 1. Raw MP3 bytes saved with .mp4 extension -> renamed to .mp3
            raw_mp3_as_mp4 = os.path.join(tmp, "disguised_song.mp4")
            subprocess.run(
                [ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.6", "-c:a", "libmp3lame", "-f", "mp3", raw_mp3_as_mp4],
                check=True, capture_output=True,
            )
            ytdlp_host.JOBS["ae1"] = {"id": "ae1", "status": "running", "final_file": raw_mp3_as_mp4, "filename": "disguised_song.mp4", "rev": 1}
            st1, _ = ytdlp_host._ensure_quicktime_mp4_compat_batch(
                ytdlp_host.JOBS["ae1"], "ae1", "t1", ffmpeg, tmp, [raw_mp3_as_mp4]
            )
            self.assertEqual(st1, "ok")
            expected_mp3 = os.path.join(tmp, "disguised_song.mp3")
            self.assertTrue(os.path.isfile(expected_mp3))
            self.assertFalse(os.path.exists(raw_mp3_as_mp4))
            self.assertEqual(ytdlp_host.JOBS["ae1"]["final_file"], expected_mp3)

            # 2. Audio-only AAC muxed in .mp4 container -> remuxed to .m4a
            aac_only_mp4 = os.path.join(tmp, "audio_only_dash.mp4")
            subprocess.run(
                [ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=520:duration=0.6", "-vn", "-c:a", "aac", aac_only_mp4],
                check=True, capture_output=True,
            )
            ytdlp_host.JOBS["ae2"] = {"id": "ae2", "status": "running", "final_file": aac_only_mp4, "filename": "audio_only_dash.mp4", "rev": 1}
            st2, _ = ytdlp_host._ensure_quicktime_mp4_compat_batch(
                ytdlp_host.JOBS["ae2"], "ae2", "t2", ffmpeg, tmp, [aac_only_mp4]
            )
            self.assertEqual(st2, "ok")
            expected_m4a = os.path.join(tmp, "audio_only_dash.m4a")
            self.assertTrue(os.path.isfile(expected_m4a))
            self.assertFalse(os.path.exists(aac_only_mp4))
            self.assertEqual(ytdlp_host.JOBS["ae2"]["final_file"], expected_m4a)

            # 3. H.264 video + MP3 audio inside .mp4 -> audio transcoded to AAC while keeping video
            mp3_in_vid_mp4 = os.path.join(tmp, "video_with_mp3.mp4")
            subprocess.run(
                [
                    ffmpeg, "-y",
                    "-f", "lavfi", "-i", "testsrc=size=160x120:rate=24:duration=0.6",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=0.6",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "libmp3lame",
                    mp3_in_vid_mp4,
                ],
                check=True, capture_output=True,
            )
            info_mp3_vid = ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, mp3_in_vid_mp4)
            self.assertTrue(info_mp3_vid["needs_transcode"])
            self.assertFalse(info_mp3_vid["needs_video"])
            self.assertTrue(info_mp3_vid["needs_audio"])
            ytdlp_host.JOBS["ae3"] = {"id": "ae3", "status": "running", "final_file": mp3_in_vid_mp4, "rev": 1}
            st3, out3 = ytdlp_host._convert_mp4_quicktime_compat(mp3_in_vid_mp4, "ae3", "t3", ffmpeg)
            self.assertEqual(st3, "ok")
            info_fixed = ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, out3)
            self.assertFalse(info_fixed["needs_transcode"])
            self.assertEqual(info_fixed["acodec"], "aac")

    def test_url_fingerprint_cancelled_retry_open_file_and_deno_runtime(self):
        # FNV-1a 64-bit known test vector ("https://example.com/watch?ep=12#player" strips non-route #player)
        fp1 = ytdlp_host._url_fingerprint("https://example.com/watch?ep=12#player")
        fp2 = ytdlp_host._url_fingerprint("https://example.com/watch?ep=12")
        fp3 = ytdlp_host._url_fingerprint("https://example.com/watch?ep=13")
        fp_spa1 = ytdlp_host._url_fingerprint("https://example.com/#/ep/1")
        fp_spa2 = ytdlp_host._url_fingerprint("https://example.com/#/ep/2")
        self.assertEqual(len(fp1), 16)
        self.assertEqual(fp1, fp2)
        self.assertNotEqual(fp1, fp3)
        self.assertNotEqual(fp_spa1, fp_spa2)

        # Deno + Node --js-runtimes
        with mock.patch.object(ytdlp_host, "_supports_js_runtimes", return_value=True):
            cmd = ytdlp_host._base_ytdlp_cmd({"yt_dlp": "/bin/yt-dlp", "deno": "/bin/deno", "node": "/bin/node", "ffmpeg": None})
            self.assertIn("--js-runtimes", cmd)
            self.assertEqual(cmd[cmd.index("--js-runtimes") + 1], "deno:/bin/deno,node:/bin/node")

        # Cancelled job keeps unredacted params["url"] for Retry while redacting IPC view, and open_file validates allowed root
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(ytdlp_host, "log"),
        ):
            signed = "https://cdn.example.com/ep1.mp4?token=KeepForRetry123"
            page = "https://site.example.com/watch?ep=1"
            jb = ytdlp_host._create_queued_job({"url": signed, "page_url": page, "referer": page, "download_dir": tmp})
            pub = ytdlp_host._job_public_view(jb)
            self.assertNotIn("KeepForRetry123", pub["url"])
            self.assertEqual(pub["page_fp"], ytdlp_host._url_fingerprint(page))
            self.assertEqual(pub["url_fp"], ytdlp_host._url_fingerprint(signed))

            ytdlp_host.CANCELLED_JOBS.add(jb["id"])
            with (
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None}),
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", return_value=(1, "")),
            ):
                ytdlp_host._download_worker(jb["id"])
            self.assertEqual(ytdlp_host.JOBS[jb["id"]]["status"], "cancelled")
            self.assertEqual(ytdlp_host.JOBS[jb["id"]]["params"]["url"], signed)

            out_fp = os.path.join(tmp, "ok.mp4")
            with open(out_fp, "wb") as f:
                f.write(b"ok")
            ytdlp_host.JOBS["of1"] = {"id": "of1", "status": "completed", "download_dir": tmp, "final_file": out_fp, "created_at": 1.0}
            with mock.patch.object(ytdlp_host, "_launch_media_file", return_value=out_fp) as m_launch:
                res_of = ytdlp_host.handle_open_file({"job_id": "of1"})
                self.assertTrue(res_of["opened"])
                m_launch.assert_called_once_with(os.path.normpath(out_fp))
            with self.assertRaises(RuntimeError):
                ytdlp_host.handle_open_file({"path": "/etc/passwd"})


@unittest.skipUnless(os.environ.get("YTDLP_RUN_INTEGRATION") == "1", "Set YTDLP_RUN_INTEGRATION=1 for live network integration tests")
class IntegrationTests(unittest.TestCase):
    def test_native_host_end_to_end(self):
        temp_dl = tempfile.mkdtemp(prefix="ytdlp_bridge_test_")
        saved_jobs_backup = None
        if os.path.exists(ytdlp_host.JOBS_STATE_PATH):
            with open(ytdlp_host.JOBS_STATE_PATH, "rb") as f:
                saved_jobs_backup = f.read()
        saved_tomb_backup = None
        if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
            with open(ytdlp_host.JOBS_TOMBSTONES_PATH, "rb") as f:
                saved_tomb_backup = f.read()
        saved_cfg_backup = None
        if os.path.exists(ytdlp_host.CONFIG_PATH):
            with open(ytdlp_host.CONFIG_PATH, "rb") as f:
                saved_cfg_backup = f.read()

        proc = subprocess.Popen(
            ["cmd.exe", "/c", HOST_BAT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            # 1. Ping
            proc.stdin.write(encode_native_msg({"action": "ping", "requestId": "r1"}))
            proc.stdin.flush()
            resp1 = read_native_msg(proc.stdout)
            self.assertIsNotNone(resp1)
            self.assertTrue(resp1["ok"], resp1)
            tools = resp1["tools"]
            for k in ("yt_dlp", "aria2c", "ffmpeg", "ffprobe", "node", "idm"):
                self.assertTrue(tools[k], f"Missing tool: {k} -> {tools}")

            # 2. Probe YouTube formats
            proc.stdin.write(encode_native_msg({
                "action": "probe_formats",
                "requestId": "r2",
                "url": TEST_YT_URL,
            }))
            proc.stdin.flush()
            resp2 = read_native_msg(proc.stdout)
            self.assertTrue(resp2["ok"], resp2)
            self.assertIn("Me at the zoo", resp2["title"])
            self.assertGreater(len(resp2["video_formats"]), 0)
            self.assertGreater(len(resp2["audio_formats"]), 0)

            # 3. Send to IDM (dry_run) - audio and progressive
            for mode in ("audio", "progressive"):
                proc.stdin.write(encode_native_msg({
                    "action": "send_to_idm",
                    "requestId": f"idm_{mode}",
                    "url": TEST_YT_URL,
                    "mode": mode,
                    "dry_run": True,
                }))
                proc.stdin.flush()
                idm_resp = read_native_msg(proc.stdout)
                self.assertTrue(idm_resp["ok"], idm_resp)
                self.assertTrue(idm_resp["direct_url"].startswith("https://"))
                self.assertEqual(idm_resp["idm_cmd"][1], "/d")
                self.assertEqual(idm_resp["idm_cmd"][2], idm_resp["direct_url"])

            # 4. Real download (best_mp4) into temp_dl
            proc.stdin.write(encode_native_msg({
                "action": "start_download",
                "requestId": "r4",
                "url": TEST_YT_URL,
                "title": "Me at the zoo",
                "preset": "best_mp4",
                "download_dir": temp_dl,
            }))
            proc.stdin.flush()

            final_job = None
            while True:
                msg = read_native_msg(proc.stdout)
                self.assertIsNotNone(msg, "Host exited unexpectedly during download")
                if msg.get("requestId") == "r4":
                    self.assertTrue(msg["ok"], msg)
                elif msg.get("type") == "job_update":
                    job = msg["job"]
                    if job["status"] in ("completed", "failed", "cancelled"):
                        final_job = job
                        break

            self.assertIsNotNone(final_job)
            self.assertEqual(final_job["status"], "completed", final_job)
            final_file = final_job.get("final_file")
            self.assertTrue(final_file and os.path.isfile(final_file), f"Missing output file: {final_job}")
            self.assertGreater(os.path.getsize(final_file), 10_000)

            # 5. Verify output has both video and audio streams using ffprobe
            ffprobe_path = ytdlp_host.discover_tools()["ffprobe"]
            probe = subprocess.run(
                [
                    ffprobe_path,
                    "-v", "error",
                    "-show_entries", "stream=codec_type",
                    "-of", "json",
                    final_file,
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)
            streams = json.loads(probe.stdout).get("streams", [])
            codec_types = {s.get("codec_type") for s in streams}
            self.assertIn("video", codec_types, streams)
            self.assertIn("audio", codec_types, streams)

            # 6. Live test on ad-gated video lkotmZNWq5I: probe prefers https & send_to_idm unlocks HTTP 200
            proc.stdin.write(encode_native_msg({
                "action": "probe_formats",
                "requestId": "r_ad_probe",
                "url": TEST_AD_GATED_YT_URL,
            }))
            proc.stdin.flush()
            ad_probe = read_native_msg(proc.stdout)
            self.assertTrue(ad_probe["ok"], ad_probe)
            for vf in ad_probe["video_formats"]:
                if vf["height"] in (1080, 720):
                    self.assertTrue(vf.get("idm_compatible"), f"Expected https format for {vf['label']}: {vf}")

            proc.stdin.write(encode_native_msg({
                "action": "send_to_idm",
                "requestId": "r_ad_idm",
                "url": TEST_AD_GATED_YT_URL,
                "mode": "audio",
                "dry_run": True,
            }))
            proc.stdin.flush()
            ad_idm = read_native_msg(proc.stdout)
            self.assertTrue(ad_idm["ok"], ad_idm)
            self.assertGreater(ad_idm["verified_size"] or 0, 1_000_000)
            self.assertTrue(ad_idm.get("size_text"))
            self.assertTrue(all(ord(c) <= 0xFFFF for c in ad_idm["filename"]), ad_idm["filename"])

            head_req = urllib.request.Request(
                ad_idm["direct_url"],
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                method="HEAD",
            )
            with urllib.request.urlopen(head_req, timeout=10) as head_resp:
                self.assertEqual(head_resp.status, 200)
                self.assertEqual(int(head_resp.headers.get("Content-Length") or 0), ad_idm["verified_size"])

            # 7. Persistence check: update customization + download_dir, restart host, verify recall
            proc.stdin.write(encode_native_msg({
                "action": "update_settings",
                "requestId": "r_set_dir",
                "settings": {
                    "download_dir": temp_dl,
                    "max_concurrent": 3,
                    "rate_limit": "15K",
                    "aria2c_connections": 8,
                    "default_preset": "720p",
                    "filename_template": "title_only",
                    "notify_on_complete": False,
                },
            }))
            proc.stdin.flush()
            set_resp = read_native_msg(proc.stdout)
            self.assertTrue(set_resp["ok"], set_resp)
            self.assertEqual(os.path.normcase(set_resp["settings"]["download_dir"]), os.path.normcase(temp_dl))
            self.assertEqual(set_resp["settings"]["max_concurrent"], 3)
            self.assertEqual(set_resp["settings"]["rate_limit"], "15K")

            # Close first host and launch a brand new host process
            for s in (proc.stdin, proc.stdout, proc.stderr):
                s.close()
            proc.wait(timeout=10)

            proc = subprocess.Popen(
                ["cmd.exe", "/c", HOST_BAT],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            proc.stdin.write(encode_native_msg({"action": "ping", "requestId": "r_restarted_ping"}))
            proc.stdin.flush()
            ping2 = read_native_msg(proc.stdout)
            self.assertTrue(ping2["ok"], ping2)
            self.assertEqual(os.path.normcase(ping2["settings"]["download_dir"]), os.path.normcase(temp_dl))
            self.assertIn(os.path.normcase(temp_dl), [os.path.normcase(d) for d in ping2["settings"]["recent_dirs"]])
            self.assertEqual(ping2["settings"]["max_concurrent"], 3)
            self.assertEqual(ping2["settings"]["rate_limit"], "15K")
            self.assertEqual(ping2["settings"]["aria2c_connections"], 8)
            self.assertEqual(ping2["settings"]["default_preset"], "720p")
            self.assertEqual(ping2["settings"]["filename_template"], "title_only")
            self.assertFalse(ping2["settings"]["notify_on_complete"])

            proc.stdin.write(encode_native_msg({
                "action": "send_to_idm",
                "requestId": "r_restarted_idm",
                "url": TEST_YT_URL,
                "mode": "audio",
                "dry_run": True,
            }))
            proc.stdin.flush()
            idm2 = read_native_msg(proc.stdout)
            self.assertTrue(idm2["ok"], idm2)
            self.assertEqual(os.path.normcase(idm2["idm_cmd"][4]), os.path.normcase(temp_dl))

            # 8. Real Pause -> Resume -> Complete lifecycle using 15K throttle then full speed
            temp_dl2 = tempfile.mkdtemp(prefix="ytdlp_pause_test_")
            try:
                proc.stdin.write(encode_native_msg({
                    "action": "start_download",
                    "requestId": "r_pause_start",
                    "url": TEST_YT_URL,
                    "title": "Pause Resume Test",
                    "preset": "best_mp4",
                    "download_dir": temp_dl2,
                    "force_duplicate": True,
                }))
                proc.stdin.flush()

                pause_job_id = None
                pause_sent = False
                paused_seen = False
                resumed_done = None

                while True:
                    msg = read_native_msg(proc.stdout)
                    self.assertIsNotNone(msg, "Host exited unexpectedly during pause/resume test")
                    if msg.get("requestId") == "r_pause_start":
                        self.assertTrue(msg["ok"], msg)
                        pause_job_id = msg["job"]["id"]
                    elif msg.get("type") == "job_update" and msg["job"]["id"] == pause_job_id:
                        jb = msg["job"]
                        if not pause_sent and jb["status"] == "running" and jb.get("stage") == "downloading":
                            pause_sent = True
                            proc.stdin.write(encode_native_msg({
                                "action": "pause_download",
                                "requestId": "r_pause_cmd",
                                "job_id": pause_job_id,
                            }))
                            proc.stdin.flush()
                        elif jb["status"] == "paused" and not paused_seen:
                            paused_seen = True
                            # Clear rate limit and wait for confirmation before resuming
                            proc.stdin.write(encode_native_msg({
                                "action": "update_settings",
                                "requestId": "r_clear_rate",
                                "settings": {"rate_limit": ""},
                            }))
                            proc.stdin.flush()
                            while True:
                                ack = read_native_msg(proc.stdout)
                                self.assertIsNotNone(ack)
                                if ack.get("requestId") == "r_clear_rate":
                                    self.assertTrue(ack["ok"], ack)
                                    break
                            proc.stdin.write(encode_native_msg({
                                "action": "resume_download",
                                "requestId": "r_resume_cmd",
                                "job_id": pause_job_id,
                            }))
                            proc.stdin.flush()
                        elif paused_seen and jb["status"] in ("completed", "failed", "cancelled"):
                            resumed_done = jb
                            break
                        elif not paused_seen and jb["status"] == "completed":
                            # In case download finished before first downloading tick
                            resumed_done = jb
                            break

                self.assertTrue(paused_seen, "Expected job to enter paused state before completing")
                self.assertIsNotNone(resumed_done)
                self.assertEqual(resumed_done["status"], "completed", resumed_done)
                r_file = resumed_done.get("final_file")
                self.assertTrue(r_file and os.path.isfile(r_file), resumed_done)
                probe2 = subprocess.run(
                    [ffprobe_path, "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", r_file],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(probe2.returncode, 0, probe2.stderr)
                ctypes2 = {s.get("codec_type") for s in json.loads(probe2.stdout).get("streams", [])}
                self.assertIn("video", ctypes2)
                self.assertIn("audio", ctypes2)
            finally:
                shutil.rmtree(temp_dl2, ignore_errors=True)

            # 9. Live v2 test: clip download (00:00-00:04) + rename conflict creating " (1).mp4" + probe_playlist
            temp_dl3 = tempfile.mkdtemp(prefix="ytdlp_clip_test_")
            try:
                for run_idx in range(2):
                    proc.stdin.write(encode_native_msg({
                        "action": "start_download",
                        "requestId": f"r_clip_{run_idx}",
                        "url": TEST_YT_URL,
                        "title": "Clip Test",
                        "preset": "best_mp4",
                        "section_start": "00:00",
                        "section_end": "00:04",
                        "download_dir": temp_dl3,
                        "force_duplicate": True,
                    }))
                    proc.stdin.flush()
                    clip_done = None
                    clip_id = None
                    while True:
                        msg = read_native_msg(proc.stdout)
                        self.assertIsNotNone(msg)
                        if msg.get("requestId") == f"r_clip_{run_idx}":
                            self.assertTrue(msg["ok"], msg)
                            clip_id = msg["job"]["id"]
                        elif msg.get("type") == "job_update" and msg["job"]["id"] == clip_id:
                            if msg["job"]["status"] in ("completed", "failed", "cancelled"):
                                clip_done = msg["job"]
                                break
                    self.assertIsNotNone(clip_done)
                    self.assertEqual(clip_done["status"], "completed", clip_done)
                    self.assertTrue(os.path.isfile(clip_done["final_file"]), clip_done)
                    if run_idx == 1:
                        self.assertIn(" (1).", clip_done["filename"])

                # Probe playlist (public YouTube playlist)
                proc.stdin.write(encode_native_msg({
                    "action": "probe_playlist",
                    "requestId": "r_pl",
                    "url": "https://www.youtube.com/playlist?list=PLMC9KNkIncKtPzgY-5rmhvj7fax8fdxoj",
                }))
                proc.stdin.flush()
                pl_resp = read_native_msg(proc.stdout)
                self.assertTrue(pl_resp["ok"], pl_resp)
                self.assertTrue(pl_resp["is_playlist"])
                self.assertGreater(len(pl_resp["entries"]), 1)
            finally:
                shutil.rmtree(temp_dl3, ignore_errors=True)
        finally:
            for s in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if s:
                        s.close()
                except Exception:
                    pass
            proc.wait(timeout=10)
            shutil.rmtree(temp_dl, ignore_errors=True)
            if saved_jobs_backup is None:
                if os.path.exists(ytdlp_host.JOBS_STATE_PATH):
                    os.remove(ytdlp_host.JOBS_STATE_PATH)
            else:
                with open(ytdlp_host.JOBS_STATE_PATH, "wb") as f:
                    f.write(saved_jobs_backup)
            if saved_tomb_backup is None:
                if os.path.exists(ytdlp_host.JOBS_TOMBSTONES_PATH):
                    os.remove(ytdlp_host.JOBS_TOMBSTONES_PATH)
            else:
                with open(ytdlp_host.JOBS_TOMBSTONES_PATH, "wb") as f:
                    f.write(saved_tomb_backup)
            if saved_cfg_backup is None:
                if os.path.exists(ytdlp_host.CONFIG_PATH):
                    os.remove(ytdlp_host.CONFIG_PATH)
            else:
                with open(ytdlp_host.CONFIG_PATH, "wb") as f:
                    f.write(saved_cfg_backup)


class Step1EngineAndPresetTests(unittest.TestCase):
    def test_hw_h264_encoder_discovery_caching_and_libx264_fallback(self):
        fake_encoders_out = (
            "Encoders:\n"
            " V....D libx264              libx264 H.264\n"
            " V....D h264_videotoolbox    VideoToolbox H.264 Encoder\n"
            " V....D h264_qsv             H.264 Intel QSV\n"
            " V....D h264_nvenc           NVIDIA NVENC H.264 encoder\n"
            " V....D h264_amf             AMD AMF H.264 Encoder\n"
            " V....D h264_vaapi           H.264/AVC (VAAPI)\n"
        )
        with mock.patch.dict(ytdlp_host._FFMPEG_HW_ENCODERS_CACHE, {}, clear=True):
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "darwin"),
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=fake_encoders_out)) as m_mac,
            ):
                c1 = ytdlp_host._get_hw_h264_encoder_candidates("/mac/ffmpeg")
                c2 = ytdlp_host._get_hw_h264_encoder_candidates("/mac/ffmpeg")
                self.assertEqual(c1, ["h264_videotoolbox"])
                self.assertEqual(c2, ["h264_videotoolbox"])
                m_mac.assert_called_once()

            with (
                mock.patch.object(ytdlp_host.sys, "platform", "win32"),
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=fake_encoders_out)) as m_win,
            ):
                cw = ytdlp_host._get_hw_h264_encoder_candidates(r"C:\ffmpeg\ffmpeg.exe")
                self.assertEqual(cw, ["h264_nvenc", "h264_qsv", "h264_amf"])
                m_win.assert_called_once()

            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch("os.path.exists", side_effect=lambda p: False if p == "/dev/dri/renderD128" else os.path.exists(p)),
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=fake_encoders_out)),
            ):
                cl_headless = ytdlp_host._get_hw_h264_encoder_candidates("/linux/headless/ffmpeg")
                self.assertEqual(cl_headless, ["h264_nvenc"])

            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch("os.path.exists", side_effect=lambda p: True if p == "/dev/dri/renderD128" else os.path.exists(p)),
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=fake_encoders_out)),
            ):
                cl_dri = ytdlp_host._get_hw_h264_encoder_candidates("/linux/dri/ffmpeg")
                self.assertEqual(cl_dri, ["h264_nvenc", "h264_vaapi"])

        # Codec argument vectors
        self.assertIn("-q:v:0", ytdlp_host._hw_h264_codec_args("h264_videotoolbox"))
        self.assertEqual(
            ytdlp_host._hw_h264_codec_args("h264_nvenc")[:6],
            ["-c:v:0", "h264_nvenc", "-preset", "p4", "-cq", "21"],
        )
        self.assertIn("-global_quality", ytdlp_host._hw_h264_codec_args("h264_qsv"))
        self.assertIn("-qp_i", ytdlp_host._hw_h264_codec_args("h264_amf"))
        self.assertEqual(
            ytdlp_host._hw_h264_codec_args("libx264"),
            ["-c:v:0", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt:v:0", "yuv420p", "-profile:v:0", "high", "-tag:v:0", "avc1"],
        )

        # get_tool_status exposes hw_encoder
        with (
            mock.patch.object(
                ytdlp_host,
                "discover_tools",
                return_value={"yt_dlp": None, "aria2c": None, "ffmpeg": "/fake/ffmpeg", "ffprobe": "/fake/ffprobe", "deno": None, "node": None, "idm": None, "platform": "win32", "supports_idm": True},
            ),
            mock.patch.object(ytdlp_host, "_get_hw_h264_encoder_candidates", return_value=["h264_nvenc", "h264_qsv"]),
        ):
            st = ytdlp_host.get_tool_status()
            self.assertEqual(st["hw_encoder"], "h264_nvenc")

        # Real-FFmpeg fallback to libx264 when a mocked HW encoder ("h264_nvenc") fails in compat, speed, and merge
        tools = ytdlp_host.discover_tools()
        ffmpeg = tools.get("ffmpeg")
        ffprobe = tools.get("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg and ffprobe required for real libx264 fallback verification")

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_get_hw_h264_encoder_candidates", return_value=["h264_nvenc"]),
        ):
            # 1) QuickTime compat fallback: h264_nvenc fails -> libx264 succeeds
            vp9_src = os.path.join(tmp, "fallback_qt.mp4")
            subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=size=160x120:rate=24:duration=0.6",
                    "-c:v", "libvpx-vp9", "-pix_fmt", "yuv420p", vp9_src,
                ],
                check=True, capture_output=True,
            )
            cmds_built = ytdlp_host._build_quicktime_compat_cmds(
                ffmpeg,
                vp9_src,
                ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, vp9_src),
            )
            self.assertEqual(len(cmds_built), 2)
            self.assertIn("h264_nvenc", cmds_built[0])
            self.assertIn("libx264", cmds_built[-1])

            ytdlp_host.JOBS["hw_qt"] = {"id": "hw_qt", "status": "running", "rev": 1}
            orig_run_prog = ytdlp_host._run_ffmpeg_progress_to_temp
            seen_qt_encoders = []

            def spy_run_prog(*args, **kwargs):
                fcmd = kwargs.get("ffmpeg_cmd") if "ffmpeg_cmd" in kwargs else args[2]
                if "h264_nvenc" in fcmd:
                    seen_qt_encoders.append("h264_nvenc")
                    return "error", "Unknown encoder 'h264_nvenc'"
                seen_qt_encoders.append("libx264")
                return orig_run_prog(*args, **kwargs)

            with mock.patch.object(ytdlp_host, "_run_ffmpeg_progress_to_temp", side_effect=spy_run_prog):
                qt_status, qt_out = ytdlp_host._convert_mp4_quicktime_compat(vp9_src, "hw_qt", "tok", ffmpeg)
            self.assertEqual(qt_status, "ok", qt_out)
            self.assertEqual(seen_qt_encoders, ["h264_nvenc", "libx264"])
            self.assertEqual(ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, vp9_src)["vcodec"], "h264")

            # 2) Speed conversion fallback: h264_nvenc fails -> libx264 succeeds (and paused does NOT retry)
            spd_src = os.path.join(tmp, "fallback_spd.mp4")
            shutil.copy2(vp9_src, spd_src)
            ytdlp_host.JOBS["hw_spd"] = {"id": "hw_spd", "status": "running", "rev": 1}
            seen_spd_encoders = []

            def spy_spd_prog(*args, **kwargs):
                fcmd = kwargs.get("ffmpeg_cmd") if "ffmpeg_cmd" in kwargs else args[2]
                if "h264_nvenc" in fcmd:
                    seen_spd_encoders.append("h264_nvenc")
                    return "error", "NVENC unavailable"
                seen_spd_encoders.append("libx264")
                return orig_run_prog(*args, **kwargs)

            with mock.patch.object(ytdlp_host, "_run_ffmpeg_progress_to_temp", side_effect=spy_spd_prog):
                spd_status, spd_out = ytdlp_host._apply_speed_ffmpeg(spd_src, 1.5, "hw_spd", "tok", ffmpeg)
            self.assertEqual(spd_status, "ok", spd_out)
            self.assertEqual(seen_spd_encoders, ["h264_nvenc", "libx264"])
            self.assertTrue(os.path.isfile(spd_out))

            spd_pause_src = os.path.join(tmp, "pause_no_retry.mp4")
            shutil.copy2(spd_out, spd_pause_src)
            with mock.patch.object(ytdlp_host, "_run_ffmpeg_progress_to_temp", return_value=("paused", "paused")) as m_paused:
                p_st, _ = ytdlp_host._apply_speed_ffmpeg(spd_pause_src, 1.5, "hw_spd", "tok", ffmpeg)
                self.assertEqual(p_st, "paused")
                m_paused.assert_called_once()

            # 3) Merge normalization fallback: h264_nvenc fails -> libx264 succeeds
            m1 = os.path.join(tmp, "m1_160.mp4")
            m2 = os.path.join(tmp, "m2_320.mp4")
            subprocess.run(
                [ffmpeg, "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=24:duration=0.5", "-c:v", "libx264", "-pix_fmt", "yuv420p", m1],
                check=True, capture_output=True,
            )
            subprocess.run(
                [ffmpeg, "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=24:duration=0.5", "-c:v", "libx264", "-pix_fmt", "yuv420p", m2],
                check=True, capture_output=True,
            )
            ytdlp_host.JOBS["c1"] = {"id": "c1", "status": "completed", "final_file": m1, "download_dir": tmp}
            ytdlp_host.JOBS["c2"] = {"id": "c2", "status": "completed", "final_file": m2, "download_dir": tmp}
            ytdlp_host.JOBS["m_hw"] = {
                "id": "m_hw",
                "status": "queued",
                "download_dir": tmp,
                "params": {
                    "is_merge_job": True,
                    "child_job_ids": ["c1", "c2"],
                    "delete_sources": False,
                    "merge_preset": "720p",
                    "merge_title": "HW Fallback Merged",
                    "target_dir": tmp,
                },
            }
            orig_step = ytdlp_host._run_ffmpeg_step
            seen_merge_encoders = []

            def spy_merge_step(jid, cmd, env):
                if "h264_nvenc" in cmd:
                    seen_merge_encoders.append("h264_nvenc")
                    return 1
                if "libx264" in cmd:
                    seen_merge_encoders.append("libx264")
                return orig_step(jid, cmd, env)

            with (
                mock.patch.object(ytdlp_host, "_run_ffmpeg_step", side_effect=spy_merge_step),
                mock.patch.object(ytdlp_host, "_schedule_queue"),
            ):
                ytdlp_host.RUNNING_JOB_IDS.add("m_hw")
                ytdlp_host.WORKER_TOKENS["m_hw"] = "mtok"
                ytdlp_host._merge_worker("m_hw", "mtok")
            self.assertEqual(ytdlp_host.JOBS["m_hw"]["status"], "completed", ytdlp_host.JOBS["m_hw"].get("error"))
            self.assertEqual(seen_merge_encoders, ["h264_nvenc", "libx264", "libx264"])
            self.assertTrue(os.path.isfile(ytdlp_host.JOBS["m_hw"]["final_file"]))

    def test_force_cfr_vfr_detection_cfr_skip_and_real_ffmpeg(self):
        self.assertIn("force_cfr", ytdlp_host.DEFAULT_SETTINGS)
        self.assertFalse(ytdlp_host.DEFAULT_SETTINGS["force_cfr"])

        # FPS parsing & snapping
        self.assertAlmostEqual(ytdlp_host._parse_ffprobe_fps("30000/1001"), 29.97002997, places=5)
        self.assertEqual(ytdlp_host._parse_ffprobe_fps("30"), 30.0)
        for bad_fps in ("0/0", "0", "-24", "300/1", "", None, True):
            self.assertIsNone(ytdlp_host._parse_ffprobe_fps(bad_fps), bad_fps)

        self.assertEqual(ytdlp_host._snap_cfr_fps(23.976, 24.0), "24000/1001")
        self.assertEqual(ytdlp_host._snap_cfr_fps(24.0, 24.0), "24")
        self.assertEqual(ytdlp_host._snap_cfr_fps(25.0, 25.0), "25")
        self.assertEqual(ytdlp_host._snap_cfr_fps(29.97, 120.0), "30000/1001")
        self.assertEqual(ytdlp_host._snap_cfr_fps(30.0, 30.0), "30")
        self.assertEqual(ytdlp_host._snap_cfr_fps(50.0, 50.0), "50")
        self.assertEqual(ytdlp_host._snap_cfr_fps(59.94, 60.0), "60000/1001")
        self.assertEqual(ytdlp_host._snap_cfr_fps(60.0, 60.0), "60")
        self.assertEqual(ytdlp_host._snap_cfr_fps(18.5, 30.0), "18.5")

        # Settings persistence for force_cfr
        saved_cfg = None
        if os.path.exists(ytdlp_host.CONFIG_PATH):
            with open(ytdlp_host.CONFIG_PATH, "rb") as f:
                saved_cfg = f.read()
        orig_settings = dict(ytdlp_host.SETTINGS)
        try:
            with mock.patch.object(ytdlp_host, "_schedule_queue"):
                s_on = ytdlp_host._apply_settings_dict({"force_cfr": "true"})
                self.assertTrue(s_on["force_cfr"])
                s_off = ytdlp_host._apply_settings_dict({"force_cfr": False})
                self.assertFalse(s_off["force_cfr"])
        finally:
            ytdlp_host.SETTINGS.clear()
            ytdlp_host.SETTINGS.update(orig_settings)
            if saved_cfg is None:
                if os.path.exists(ytdlp_host.CONFIG_PATH):
                    os.remove(ytdlp_host.CONFIG_PATH)
            else:
                with open(ytdlp_host.CONFIG_PATH, "wb") as f:
                    f.write(saved_cfg)

        # VFR H.264 stream: skipped when force_cfr=False, transcoded with -r 30000/1001 when force_cfr=True
        vfr_probe = {
            "format": {"duration": "5.0"},
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "h264",
                    "codec_tag_string": "avc1",
                    "pix_fmt": "yuv420p",
                    "width": 1280,
                    "height": 720,
                    "r_frame_rate": "120/1",
                    "avg_frame_rate": "29.97",
                },
                {"index": 1, "codec_type": "audio", "codec_name": "aac"},
            ],
        }
        cfr_probe = {
            "format": {"duration": "5.0"},
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "h264",
                    "codec_tag_string": "avc1",
                    "pix_fmt": "yuv420p",
                    "width": 1280,
                    "height": 720,
                    "r_frame_rate": "30/1",
                    "avg_frame_rate": "30/1",
                },
                {"index": 1, "codec_type": "audio", "codec_name": "aac"},
            ],
        }
        with mock.patch.object(ytdlp_host, "_read_ffprobe", return_value=vfr_probe):
            info_vfr_off = ytdlp_host._inspect_quicktime_mp4_compat("ffprobe", "vfr.mp4", force_cfr=False)
            self.assertTrue(info_vfr_off["is_vfr"])
            self.assertEqual(info_vfr_off["target_cfr"], "30000/1001")
            self.assertFalse(info_vfr_off["needs_video"])
            self.assertFalse(info_vfr_off["needs_transcode"])

            info_vfr_on = ytdlp_host._inspect_quicktime_mp4_compat("ffprobe", "vfr.mp4", force_cfr=True)
            self.assertTrue(info_vfr_on["is_vfr"])
            self.assertTrue(info_vfr_on["needs_video"])
            self.assertTrue(info_vfr_on["needs_transcode"])

        with (
            mock.patch.object(ytdlp_host, "_ffmpeg_supports_fps_mode", return_value=True),
            mock.patch.object(ytdlp_host, "_get_hw_h264_encoder_candidates", return_value=[]),
        ):
            cmds = ytdlp_host._build_quicktime_compat_cmds("ffmpeg", "vfr.mp4", info_vfr_on)
            self.assertEqual(len(cmds), 1)
            self.assertIn("-fps_mode", cmds[0])
            self.assertEqual(cmds[0][cmds[0].index("-fps_mode") + 1], "cfr")
            self.assertIn("-r", cmds[0])
            self.assertEqual(cmds[0][cmds[0].index("-r") + 1], "30000/1001")

        # CFR H.264 stream (30/1 == 30/1) must skip transcode even when force_cfr=True
        with mock.patch.object(ytdlp_host, "_read_ffprobe", return_value=cfr_probe):
            info_cfr = ytdlp_host._inspect_quicktime_mp4_compat("ffprobe", "cfr.mp4", force_cfr=True)
            self.assertFalse(info_cfr["is_vfr"])
            self.assertEqual(info_cfr["target_cfr"], "30")
            self.assertFalse(info_cfr["needs_video"])
            self.assertFalse(info_cfr["needs_transcode"])

        # _download_worker passes force_cfr=True even on Linux when SETTINGS["force_cfr"] is enabled
        with (
            tempfile.TemporaryDirectory() as target_dir,
            mock.patch.object(ytdlp_host.sys, "platform", "linux"),
            mock.patch.dict(ytdlp_host.SETTINGS, {"force_cfr": True}),
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}),
        ):
            def fake_linux_dl(_jid, job, _cmd, _env):
                fp = os.path.join(job["stage_dir"], "vfr_clip.mp4")
                with open(fp, "wb") as f:
                    f.write(b"vfr-mp4")
                job["final_file"] = fp
                return 0, ""

            with (
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_linux_dl),
                mock.patch.object(ytdlp_host, "_ensure_quicktime_mp4_compat_batch", return_value=("ok", "")) as m_cfr_batch,
            ):
                jb = ytdlp_host._create_queued_job({"url": TEST_YT_URL, "preset": "best_mp4", "download_dir": target_dir})
                ytdlp_host._download_worker(jb["id"])
                m_cfr_batch.assert_called_once()
                self.assertTrue(m_cfr_batch.call_args.kwargs.get("force_cfr"))

        # Real-FFmpeg VFR -> CFR lock verification
        tools = ytdlp_host.discover_tools()
        ffmpeg = tools.get("ffmpeg")
        ffprobe = tools.get("ffprobe")
        if ffmpeg and ffprobe:
            with (
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.object(ytdlp_host, "JOBS", {}),
                mock.patch.object(ytdlp_host, "_emit_job"),
                mock.patch.object(ytdlp_host, "log"),
            ):
                vfr_fp = os.path.join(tmp, "real_vfr.mp4")
                subprocess.run(
                    [
                        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "testsrc=size=160x120:rate=60:duration=1",
                        "-vf", "select='not(mod(n,2))+eq(n,5)'",
                        "-fps_mode", "vfr", "-c:v", "libx264", "-pix_fmt", "yuv420p", vfr_fp,
                    ],
                    check=True, capture_output=True,
                )
                pre_info = ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, vfr_fp, force_cfr=True)
                self.assertTrue(pre_info["is_vfr"], pre_info)
                self.assertTrue(pre_info["needs_transcode"], pre_info)
                ytdlp_host.JOBS["cfr1"] = {"id": "cfr1", "status": "running", "rev": 1}
                st_skip, _ = ytdlp_host._convert_mp4_quicktime_compat(vfr_fp, "cfr1", "t1", ffmpeg, force_cfr=False)
                self.assertEqual(st_skip, "skipped")
                st_cfr, _ = ytdlp_host._convert_mp4_quicktime_compat(vfr_fp, "cfr1", "t1", ffmpeg, force_cfr=True)
                self.assertEqual(st_cfr, "ok")
                post_info = ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, vfr_fp, force_cfr=True)
                self.assertFalse(post_info["is_vfr"], post_info)
                self.assertFalse(post_info["needs_transcode"], post_info)

    def test_audio_wav_preset_args_routing_and_real_ffmpeg_speed(self):
        self.assertIn("audio_wav", ytdlp_host.VALID_PRESETS)
        self.assertEqual(ytdlp_host.AUDIO_SPEED_CODECS[".wav"], ("pcm_s16le", "-ar", "48000"))

        tools_mock = {"yt_dlp": "yt-dlp", "aria2c": "aria2c", "ffmpeg": "ffmpeg", "node": None}
        wav_cmd = ytdlp_host._build_download_args(
            tools=tools_mock,
            url=TEST_YT_URL,
            preset="audio_wav",
            format_id=None,
            merge_audio=False,
            download_dir=tempfile.gettempdir(),
            use_aria2c=True,
            embed_subs=True,
            embed_thumbnail=True,
        )
        self.assertIn("-x", wav_cmd)
        self.assertIn("--audio-format", wav_cmd)
        self.assertEqual(wav_cmd[wav_cmd.index("--audio-format") + 1], "wav")
        self.assertIn("--postprocessor-args", wav_cmd)
        self.assertEqual(wav_cmd[wav_cmd.index("--postprocessor-args") + 1], "ExtractAudio:-ar 48000")
        self.assertNotIn("--embed-thumbnail", wav_cmd)
        self.assertNotIn("--write-subs", wav_cmd)

        wav_clip_cmd = ytdlp_host._build_download_args(
            tools=tools_mock,
            url=TEST_YT_URL,
            preset="audio_wav",
            format_id=None,
            merge_audio=False,
            download_dir=tempfile.gettempdir(),
            use_aria2c=True,
            embed_subs=False,
            section="*00:05-00:15",
        )
        self.assertEqual(wav_clip_cmd[wav_clip_cmd.index("-f") + 1], "ba[protocol^=m3u8]/ba/b")

        # Category routing routes audio_wav to audio_dir
        with (
            tempfile.TemporaryDirectory() as cat_tmp,
            mock.patch.dict(
                ytdlp_host.SETTINGS,
                {"use_category_dirs": True, "video_dir": os.path.join(cat_tmp, "Vid"), "audio_dir": os.path.join(cat_tmp, "Aud")},
            ),
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
        ):
            jb_wav = ytdlp_host._create_queued_job({"url": TEST_YT_URL, "preset": "audio_wav"})
            self.assertEqual(jb_wav["download_dir"], os.path.abspath(os.path.join(cat_tmp, "Aud")))

        # Real FFmpeg speed scaling on .wav preserves 48kHz PCM s16le
        tools = ytdlp_host.discover_tools()
        ffmpeg = tools.get("ffmpeg")
        ffprobe = tools.get("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg and ffprobe required for WAV speed test")

        with (
            tempfile.TemporaryDirectory() as stage,
            mock.patch.dict(ytdlp_host.JOBS, {"wav-spd": {"id": "wav-spd", "status": "running"}}),
            mock.patch.dict(ytdlp_host.WORKER_TOKENS, {"wav-spd": "wtok"}),
            mock.patch.object(ytdlp_host, "_emit_job"),
        ):
            wav_src = os.path.join(stage, "studio.wav")
            subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=3", "-c:a", "pcm_s16le", wav_src],
                check=True, capture_output=True,
            )
            st, wav_out = ytdlp_host._apply_speed_ffmpeg(wav_src, 1.5, "wav-spd", "wtok", ffmpeg)
            self.assertEqual(st, "ok", wav_out)
            self.assertTrue(wav_out.endswith(" [1.5x].wav"), wav_out)
            self.assertTrue(os.path.isfile(wav_out))
            self.assertFalse(os.path.exists(wav_src))
            probed = ytdlp_host._read_ffprobe(ffprobe, wav_out)
            a_streams = [s for s in (probed.get("streams") or []) if s.get("codec_type") == "audio"]
            self.assertEqual(len(a_streams), 1)
            self.assertEqual(a_streams[0].get("codec_name"), "pcm_s16le")
            self.assertEqual(str(a_streams[0].get("sample_rate")), "48000")
            dur = float((probed.get("format") or {}).get("duration") or 0)
            self.assertGreater(dur, 1.7)
            self.assertLess(dur, 2.3)

    def test_clip_gif_preset_args_and_real_ffmpeg_palette_conversion(self):
        self.assertIn("clip_gif", ytdlp_host.VALID_PRESETS)
        self.assertNotIn(".gif", ytdlp_host.SIDECAR_MEDIA_SKIP_EXTS)

        tools_mock = {"yt_dlp": "yt-dlp", "aria2c": "aria2c", "ffmpeg": "ffmpeg", "node": None}
        # Unclipped URL defaults to *0-20 safety cap, disables aria2c/subs/embed_thumbnail
        gif_cmd = ytdlp_host._build_download_args(
            tools=tools_mock,
            url=TEST_YT_URL,
            preset="clip_gif",
            format_id=None,
            merge_audio=True,
            download_dir=tempfile.gettempdir(),
            use_aria2c=True,
            embed_subs=True,
            embed_thumbnail=True,
            split_chapters=True,
        )
        self.assertIn("--download-sections", gif_cmd)
        self.assertEqual(gif_cmd[gif_cmd.index("--download-sections") + 1], "*0-20")
        self.assertNotIn("--downloader", gif_cmd)
        self.assertNotIn("--embed-thumbnail", gif_cmd)
        self.assertNotIn("--write-subs", gif_cmd)
        self.assertNotIn("--split-chapters", gif_cmd)
        self.assertIn("height<=720", gif_cmd[gif_cmd.index("-f") + 1])

        # Open-ended section *60-inf capped to 30s (*60-90)
        gif_open_cmd = ytdlp_host._build_download_args(
            tools=tools_mock,
            url=TEST_YT_URL,
            preset="clip_gif",
            format_id=None,
            merge_audio=False,
            download_dir=tempfile.gettempdir(),
            use_aria2c=False,
            embed_subs=False,
            section="*60-inf",
        )
        self.assertEqual(gif_open_cmd[gif_open_cmd.index("--download-sections") + 1], "*60-90")

        tools = ytdlp_host.discover_tools()
        ffmpeg = tools.get("ffmpeg")
        ffprobe = tools.get("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg and ffprobe required for real GIF conversion test")

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(ytdlp_host, "JOBS", {}),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(ytdlp_host, "_emit_job") as m_emit,
        ):
            # 1) Direct _convert_staged_to_gif (1.0x and 1.5x speed)
            src1 = os.path.join(tmp, "demo_clip.mp4")
            subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=1.2", "-c:v", "libx264", "-pix_fmt", "yuv420p", src1],
                check=True, capture_output=True,
            )
            src2 = os.path.join(tmp, "fast_clip.mp4")
            shutil.copy2(src1, src2)

            job1 = {"id": "g1", "status": "running", "rev": 1}
            ytdlp_host.JOBS["g1"] = job1
            st1, gif1 = ytdlp_host._convert_staged_to_gif(job1, "g1", "gtok1", ffmpeg, ffprobe, src1, playback_speed=None)
            self.assertEqual(st1, "ok", gif1)
            self.assertEqual(os.path.basename(gif1), "demo_clip.gif")
            self.assertFalse(os.path.exists(src1))
            self.assertTrue(os.path.isfile(gif1))
            with open(gif1, "rb") as f:
                self.assertEqual(f.read(6), b"GIF89a")
            self.assertEqual(job1["final_file"], gif1)
            self.assertEqual(job1["filename"], "demo_clip.gif")
            self.assertIn("converting_gif", [c.args[0]["status_code"] for c in m_emit.call_args_list])

            job2 = {"id": "g2", "status": "running", "rev": 1}
            ytdlp_host.JOBS["g2"] = job2
            st2, gif2 = ytdlp_host._convert_staged_to_gif(job2, "g2", "gtok2", ffmpeg, ffprobe, src2, playback_speed=1.5)
            self.assertEqual(st2, "ok", gif2)
            self.assertEqual(os.path.basename(gif2), "fast_clip [1.5x].gif")
            self.assertFalse(os.path.exists(src2))
            with open(gif2, "rb") as f:
                self.assertEqual(f.read(6), b"GIF89a")
            self.assertEqual(job2["filename"], "fast_clip [1.5x].gif")

            # 2) End-to-end _download_worker with preset="clip_gif", playback_speed=1.5, and conflict_policy="skip"
            out_dir = os.path.join(tmp, "downloads")
            os.makedirs(out_dir, exist_ok=True)

            def fake_gif_dl(_jid, j_obj, _cmd, _env):
                staged_mp4 = os.path.join(j_obj["stage_dir"], "Worker Clip.mp4")
                subprocess.run(
                    [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=200x120:rate=24:duration=1.0", "-c:v", "libx264", "-pix_fmt", "yuv420p", staged_mp4],
                    check=True, capture_output=True,
                )
                j_obj["final_file"] = staged_mp4
                j_obj["filename"] = "Worker Clip.mp4"
                return 0, ""

            with (
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": ffmpeg, "ffprobe": ffprobe}),
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_gif_dl),
            ):
                w_job = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "preset": "clip_gif",
                    "download_dir": out_dir,
                    "playback_speed": 1.5,
                    "conflict_policy": "skip",
                })
                ytdlp_host._download_worker(w_job["id"])
                done_job = ytdlp_host.JOBS[w_job["id"]]
                self.assertEqual(done_job["status"], "completed", done_job)
                self.assertEqual(done_job["filename"], "Worker Clip [1.5x].gif")
                self.assertTrue(os.path.isfile(done_job["final_file"]))
                with open(done_job["final_file"], "rb") as f:
                    self.assertEqual(f.read(6), b"GIF89a")

    def test_handle_save_thumbnail_png_webp_conversion_and_cleanup(self):
        tools_real = ytdlp_host.discover_tools()
        ffmpeg = tools_real.get("ffmpeg")

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.dict(
                ytdlp_host.SETTINGS,
                {
                    "download_dir": tmp,
                    "use_category_dirs": True,
                    "video_dir": os.path.join(tmp, "VideosSub"),
                    "conflict_policy": "rename",
                    "filename_template": "title_id",
                },
            ),
        ):
            # 1) yt-dlp writes .png directly + ephemeral cookie cleanup + temp subdir cleanup + conflict rename
            seen_cookie_paths = []

            def fake_ytdlp_png(cmd, **kw):
                if "--cookies" in cmd:
                    ck_p = cmd[cmd.index("--cookies") + 1]
                    self.assertTrue(os.path.isfile(ck_p))
                    seen_cookie_paths.append(ck_p)
                out_tpl = cmd[cmd.index("-o") + 1]
                base_dir = kw.get("cwd") or ""
                resolved_tpl = out_tpl if os.path.isabs(out_tpl) else os.path.join(base_dir, out_tpl)
                png_path = resolved_tpl.replace("%(ext)s", "png")
                with open(png_path, "wb") as f:
                    f.write(b"\x89PNG\r\n\x1a\nfake-png-payload")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with (
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None, "deno": None, "node": None}),
                mock.patch("subprocess.run", side_effect=fake_ytdlp_png),
            ):
                res1 = ytdlp_host.handle_request({
                    "action": "save_thumbnail",
                    "url": TEST_YT_URL,
                    "title": "My Video Thumb",
                    "referer": "https://www.youtube.com/",
                    "cookies_txt": "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tsid\txyz\n",
                })
                res2 = ytdlp_host.handle_save_thumbnail({
                    "url": TEST_YT_URL,
                    "title": "My Video Thumb",
                })

            self.assertEqual(res1["filename"], "My Video Thumb.png")
            self.assertEqual(os.path.dirname(res1["file"]), os.path.abspath(tmp))
            self.assertTrue(os.path.isfile(res1["file"]))
            self.assertEqual(res2["filename"], "My Video Thumb (1).png")
            self.assertTrue(os.path.isfile(res2["file"]))
            self.assertEqual(len(seen_cookie_paths), 1)
            self.assertFalse(os.path.exists(seen_cookie_paths[0]))
            self.assertEqual([n for n in os.listdir(tmp) if n.startswith(".ytdlp_thumb_")], [])

            # 2) yt-dlp leaves .webp -> converted to valid .png via real ffmpeg
            if ffmpeg:
                real_subproc_run = subprocess.run

                def fake_ytdlp_webp_or_real_ffmpeg(cmd, **kw):
                    if cmd and cmd[0] == "yt-dlp":
                        out_tpl = cmd[cmd.index("-o") + 1]
                        base_dir = kw.get("cwd") or ""
                        resolved_tpl = out_tpl if os.path.isabs(out_tpl) else os.path.join(base_dir, out_tpl)
                        webp_path = resolved_tpl.replace("%(ext)s", "webp")
                        real_subproc_run(
                            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=green:s=64x36:d=1", "-frames:v", "1", webp_path],
                            check=True, capture_output=True,
                        )
                        return mock.Mock(returncode=0, stdout="", stderr="")
                    return real_subproc_run(cmd, **kw)

                with (
                    mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": ffmpeg, "deno": None, "node": None}),
                    mock.patch("subprocess.run", side_effect=fake_ytdlp_webp_or_real_ffmpeg),
                ):
                    res_webp = ytdlp_host.handle_save_thumbnail({
                        "url": TEST_YT_URL,
                        "title": "WebP Converted Thumb",
                    })
                self.assertEqual(res_webp["filename"], "WebP Converted Thumb.png")
                self.assertTrue(os.path.isfile(res_webp["file"]))
                with open(res_webp["file"], "rb") as f:
                    self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
                self.assertEqual([n for n in os.listdir(tmp) if n.startswith(".ytdlp_thumb_")], [])

            # 3) Missing thumbnail raises RuntimeError and cleans up temp dir & cookies
            failed_ck = []

            def fake_ytdlp_no_thumb(cmd, **_kw):
                if "--cookies" in cmd:
                    failed_ck.append(cmd[cmd.index("--cookies") + 1])
                return mock.Mock(returncode=1, stdout="", stderr="ERROR: Unable to download thumbnail")

            with (
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None, "deno": None, "node": None}),
                mock.patch("subprocess.run", side_effect=fake_ytdlp_no_thumb),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    ytdlp_host.handle_save_thumbnail({
                        "url": TEST_YT_URL,
                        "cookies_txt": "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\ta\tb\n",
                    })
                self.assertIn("thumbnail", str(ctx.exception).lower())
            self.assertEqual(len(failed_ck), 1)
            self.assertFalse(os.path.exists(failed_ck[0]))
            self.assertEqual([n for n in os.listdir(tmp) if n.startswith(".ytdlp_thumb_")], [])

    def test_step1_adversarial_regressions(self):
        tools_real = ytdlp_host.discover_tools()
        ffmpeg = tools_real.get("ffmpeg")
        ffprobe = tools_real.get("ffprobe")

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
            mock.patch.dict(ytdlp_host.SETTINGS, {"download_dir": tmp, "force_cfr": False}),
        ):
            # 1) _create_queued_job & handle_start_batch guard clip_gif merge/split_chapters and persist force_cfr
            q_gif = ytdlp_host._create_queued_job({
                "url": TEST_YT_URL,
                "title": "Demo GIF",
                "preset": "clip_gif",
                "split_chapters": True,
                "force_cfr": True,
            })
            self.assertNotIn("[Chapters]", q_gif["title"])
            self.assertFalse(q_gif["params"]["split_chapters"])
            self.assertTrue(q_gif["params"]["force_cfr"])

            batch_res = ytdlp_host.handle_start_batch({
                "items": [TEST_YT_URL, TEST_AD_GATED_YT_URL],
                "preset": "clip_gif",
                "merge_playlist": True,
                "force_cfr": True,
            })
            self.assertIsNone(batch_res.get("merge_job_id"))
            for j in ytdlp_host.JOBS.values():
                self.assertNotEqual(j.get("preset"), "playlist_merge")
                self.assertTrue(j["params"]["force_cfr"])

            # 2) _apply_speed_ffmpeg tries all HW candidates in order (h264_nvenc -> h264_qsv -> libx264)
            tried_speed_encs = []

            def fake_run_speed_progress(**kw):
                cmd = kw["ffmpeg_cmd"]
                v_idx = cmd.index("-c:v:0") + 1
                enc = cmd[v_idx]
                tried_speed_encs.append(enc)
                if enc == "h264_nvenc":
                    return "error", "No NVIDIA device"
                fd, tmp_f = tempfile.mkstemp(dir=tmp, suffix=".mp4")
                os.write(fd, b"ok")
                os.close(fd)
                return "ok", tmp_f

            src_dummy = os.path.join(tmp, "dummy.mp4")
            with open(src_dummy, "wb") as f:
                f.write(b"src")
            with (
                mock.patch.object(ytdlp_host, "_probe_media_streams", return_value={
                    "duration": 2.0, "has_audio": False, "has_video": True,
                    "has_attached_pic": False, "attached_pic_indices": [], "has_subtitles": False,
                    "avg_fps": 29.97, "r_fps": 1000.0,
                }),
                mock.patch.object(ytdlp_host, "_get_hw_h264_encoder_candidates", return_value=["h264_nvenc", "h264_qsv", "h264_amf"]),
                mock.patch.object(ytdlp_host, "_ffmpeg_supports_fps_mode", return_value=True),
                mock.patch.object(ytdlp_host, "_run_ffmpeg_progress_to_temp", side_effect=fake_run_speed_progress),
            ):
                st_sp, out_sp = ytdlp_host._apply_speed_ffmpeg(src_dummy, 1.5, "sp1", "tok1", "ffmpeg", force_cfr=True)
            self.assertEqual(st_sp, "ok", out_sp)
            self.assertEqual(tried_speed_encs, ["h264_nvenc", "h264_qsv"])

            # 3) Real FFmpeg: VFR MP4 + playback_speed=1.5 + force_cfr=True produces locked CFR MP4
            if ffmpeg and ffprobe:
                vfr_src = os.path.join(tmp, "vfr_speed.mp4")
                subprocess.run(
                    [
                        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "testsrc=size=160x90:rate=60:duration=1.2",
                        "-vf", "select='not(mod(n,2))+gt(t,0.6)*mod(n,2)'",
                        "-fps_mode", "vfr", "-c:v", "libx264", "-pix_fmt", "yuv420p", vfr_src,
                    ],
                    check=True, capture_output=True,
                )
                ytdlp_host.JOBS["cfr_sp"] = {"id": "cfr_sp", "status": "running", "rev": 1}
                st_cfr, out_cfr = ytdlp_host._apply_speed_ffmpeg(
                    vfr_src, 1.5, "cfr_sp", "tok_cfr", ffmpeg, force_cfr=True
                )
                self.assertEqual(st_cfr, "ok", out_cfr)
                insp = ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, out_cfr, force_cfr=True)
                self.assertFalse(insp["is_vfr"], insp)
                self.assertFalse(insp["needs_transcode"], insp)

                # 4) clip_gif paused during _convert_staged_to_gif resumes WITHOUT re-running yt-dlp
                dl_calls = []

                def fake_ytdlp_once(_jid, j_obj, _cmd, _env):
                    dl_calls.append(1)
                    staged_mp4 = os.path.join(j_obj["stage_dir"], "Resume Clip.mp4")
                    subprocess.run(
                        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=20:duration=0.6", "-c:v", "libx264", "-pix_fmt", "yuv420p", staged_mp4],
                        check=True, capture_output=True,
                    )
                    j_obj["final_file"] = staged_mp4
                    j_obj["filename"] = "Resume Clip.mp4"
                    return 0, ""

                real_convert_gif = ytdlp_host._convert_staged_to_gif
                gif_attempts = []

                def pause_first_gif_then_succeed(job_obj, jid, tok, *args, **kwargs):
                    gif_attempts.append(1)
                    if len(gif_attempts) == 1:
                        with ytdlp_host.STATE_LOCK:
                            ytdlp_host.PAUSED_JOBS.add(jid)
                        return "paused", "GIF conversion paused."
                    return real_convert_gif(job_obj, jid, tok, *args, **kwargs)

                out_gif_dir = os.path.join(tmp, "gif_resume_out")
                os.makedirs(out_gif_dir, exist_ok=True)
                with (
                    mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": ffmpeg, "ffprobe": ffprobe}),
                    mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_ytdlp_once),
                    mock.patch.object(ytdlp_host, "_convert_staged_to_gif", side_effect=pause_first_gif_then_succeed),
                ):
                    g_job = ytdlp_host._create_queued_job({
                        "url": TEST_YT_URL,
                        "preset": "clip_gif",
                        "download_dir": out_gif_dir,
                        "conflict_policy": "overwrite",
                    })
                    ytdlp_host._download_worker(g_job["id"])
                    paused_job = ytdlp_host.JOBS[g_job["id"]]
                    self.assertEqual(paused_job["status"], "paused")
                    self.assertTrue(os.path.isfile(paused_job["gif_stage_source"]))
                    self.assertNotIn("gif_stage_source", ytdlp_host._job_public_view(paused_job))

                    # Second worker run (resume): yt-dlp must NOT be called again!
                    paused_job["status"] = "queued"
                    ytdlp_host._download_worker(g_job["id"])
                    resumed_job = ytdlp_host.JOBS[g_job["id"]]
                    self.assertEqual(resumed_job["status"], "completed", resumed_job)
                    self.assertEqual(len(dl_calls), 1)
                    self.assertEqual(len(gif_attempts), 2)
                    self.assertNotIn("gif_stage_source", resumed_job)
                    self.assertTrue(resumed_job["final_file"].endswith(".gif"))
                    self.assertTrue(os.path.isfile(resumed_job["final_file"]))


class Step2ClipboardTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "Live NSPasteboard test requires macOS")
    def test_macos_live_named_pasteboard_nsurl_unicode_brackets(self):
        osa = ytdlp_host._find_exe(["osascript", "/usr/bin/osascript"])
        if not osa:
            self.skipTest("osascript not available")

        pb_name = f"com.antigravity.ytdlp.test.{os.getpid()}"
        pb_env = os.environ.copy()
        pb_env["YTDLP_CLIP_PB_NAME"] = pb_name

        release_jxa = (
            'ObjC.import("AppKit");\n'
            'function run() {\n'
            '  var pbName = ObjC.unwrap($.NSProcessInfo.processInfo.environment.objectForKey("YTDLP_CLIP_PB_NAME"));\n'
            '  if (pbName) {\n'
            '    var pb = $.NSPasteboard.pasteboardWithName($(pbName));\n'
            '    pb.clearContents;\n'
            '    pb.releaseGlobally;\n'
            '  }\n'
            '  return "released";\n'
            '}\n'
        )
        readback_jxa = (
            'ObjC.import("Foundation");\n'
            'ObjC.import("AppKit");\n'
            'function run() {\n'
            '  var pbName = ObjC.unwrap($.NSProcessInfo.processInfo.environment.objectForKey("YTDLP_CLIP_PB_NAME"));\n'
            '  var pb = $.NSPasteboard.pasteboardWithName($(pbName));\n'
            '  var objs = pb.readObjectsForClassesOptions(\n'
            '    $.NSArray.arrayWithObject($.NSURL.class),\n'
            '    $.NSDictionary.dictionary\n'
            '  );\n'
            '  var cnt = objs ? Number(objs.count) : 0;\n'
            '  if (cnt < 1) return JSON.stringify({ count: 0 });\n'
            '  var u = objs.objectAtIndex(0).filePathURL;\n'
            '  return JSON.stringify({\n'
            '    count: cnt,\n'
            '    isFile: Boolean(u.fileURL),\n'
            '    scheme: ObjC.unwrap(u.scheme),\n'
            '    path: ObjC.unwrap(u.path)\n'
            '  });\n'
            '}\n'
        )

        with tempfile.TemporaryDirectory(prefix="ytdlp_clip_mac_") as tmp:
            tricky_name = "Bài Hát 'Test' [abc_123].mp4"
            target_file = os.path.join(tmp, tricky_name)
            with open(target_file, "wb") as f:
                f.write(b"\x00\x00\x00\x18ftypmp42test-payload")

            try:
                copied = ytdlp_host._copy_file_to_clipboard(target_file, pasteboard_name=pb_name)
                self.assertEqual(copied, os.path.normpath(os.path.abspath(target_file)))

                res = subprocess.run(
                    [osa, "-l", "JavaScript", "-e", readback_jxa],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=6,
                    env=pb_env,
                    check=True,
                )
                payload = json.loads(res.stdout.strip())
                self.assertEqual(payload["count"], 1)
                self.assertTrue(payload["isFile"])
                self.assertEqual(payload["scheme"], "file")
                self.assertTrue(os.path.samefile(payload["path"], target_file))
                self.assertEqual(
                    unicodedata.normalize("NFC", os.path.basename(payload["path"])),
                    unicodedata.normalize("NFC", tricky_name),
                )
            finally:
                subprocess.run(
                    [osa, "-l", "JavaScript", "-e", release_jxa],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=6,
                    env=pb_env,
                )

    def test_handle_copy_file_clipboard_security_and_dispatch(self):
        with tempfile.TemporaryDirectory(prefix="ytdlp_clip_sec_") as root_tmp:
            allowed_dir = os.path.join(root_tmp, "allowed_downloads")
            outside_dir = os.path.join(root_tmp, "outside_secret")
            os.makedirs(allowed_dir, exist_ok=True)
            os.makedirs(outside_dir, exist_ok=True)

            allowed_file = os.path.join(allowed_dir, "Bài Hát [abc_123].mp4")
            outside_file = os.path.join(outside_dir, "secret_outside.mp4")
            with open(allowed_file, "wb") as f:
                f.write(b"allowed-media")
            with open(outside_file, "wb") as f:
                f.write(b"outside-data")

            missing_file = os.path.join(allowed_dir, "deleted_video.mp4")

            with (
                mock.patch.object(ytdlp_host, "log"),
                mock.patch.dict(
                    ytdlp_host.SETTINGS,
                    {
                        "download_dir": allowed_dir,
                        "video_dir": os.path.join(allowed_dir, "Videos"),
                        "audio_dir": os.path.join(allowed_dir, "Music"),
                        "recent_dirs": [allowed_dir],
                    },
                    clear=False,
                ),
                mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
                mock.patch.object(
                    ytdlp_host,
                    "_copy_file_to_clipboard",
                    side_effect=lambda p, **_kw: p,
                ) as m_copy,
            ):
                # 1) Rejects disallowed path outside allowed roots even when file exists
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_copy_file_clipboard({"path": outside_file})
                m_copy.assert_not_called()

                # 2) Rejects missing file inside allowed download_dir
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_copy_file_clipboard({"path": missing_file})
                m_copy.assert_not_called()

                # 3) Rejects empty request with neither job_id nor path
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_copy_file_clipboard({})
                m_copy.assert_not_called()

                # 4) Resolves job_id -> JOBS[job_id]["final_file"] and dispatches via handle_request
                ytdlp_host.JOBS["job_clip_1"] = {
                    "id": "job_clip_1",
                    "status": "completed",
                    "download_dir": allowed_dir,
                    "final_file": allowed_file,
                }
                res_job = ytdlp_host.handle_request({
                    "action": "copy_file_clipboard",
                    "job_id": "job_clip_1",
                    "path": outside_file,
                })
                expected_norm = os.path.normpath(os.path.abspath(allowed_file))
                self.assertEqual(
                    res_job,
                    {
                        "copied": True,
                        "path": expected_norm,
                        "filename": "Bài Hát [abc_123].mp4",
                    },
                )
                m_copy.assert_called_once_with(expected_norm)

                # 5) Falls back to allowed path when job_id is unknown
                m_copy.reset_mock()
                res_path = ytdlp_host.handle_request({
                    "action": "copy_file_clipboard",
                    "job_id": "nonexistent_job",
                    "path": allowed_file,
                })
                self.assertTrue(res_path["copied"])
                self.assertEqual(res_path["path"], expected_norm)
                self.assertEqual(res_path["filename"], "Bài Hát [abc_123].mp4")
                m_copy.assert_called_once_with(expected_norm)

                # 6) Blocks symlink inside allowed_dir escaping to outside_file even if set as job["final_file"]
                m_copy.reset_mock()
                sym_escape = os.path.join(allowed_dir, "escape_link.mp4")
                os.symlink(outside_file, sym_escape)
                ytdlp_host.JOBS["job_sym_escape"] = {
                    "id": "job_sym_escape",
                    "status": "completed",
                    "download_dir": allowed_dir,
                    "final_file": sym_escape,
                }
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_copy_file_clipboard({"job_id": "job_sym_escape"})
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_open_file({"job_id": "job_sym_escape"})
                m_copy.assert_not_called()

                # 7) Blocks non-completed jobs, unhashable job_id types, and unanchored stderr FINAL_FILE_MARKER injection
                ytdlp_host.JOBS["job_failed"] = {
                    "id": "job_failed",
                    "status": "failed",
                    "download_dir": allowed_dir,
                    "final_file": allowed_file,
                }
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_copy_file_clipboard({"job_id": "job_failed"})
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_copy_file_clipboard({"job_id": {"unhashable": True}})
                m_copy.assert_not_called()

                poison_job: dict = {}
                self.assertFalse(
                    ytdlp_host.parse_progress_line(
                        f"ERROR: [generic] Unsupported URL: https://evil.example/{ytdlp_host.FINAL_FILE_MARKER}{outside_file}",
                        poison_job,
                    )
                )
                self.assertNotIn("final_file", poison_job)

            # 6) _copy_file_to_clipboard directly rejects missing file before spawning OS tools
            with self.assertRaises(RuntimeError):
                ytdlp_host._copy_file_to_clipboard(missing_file)

    def test_macos_mocked_env_and_error_handling(self):
        with tempfile.TemporaryDirectory(prefix="ytdlp_clip_mac_mock_") as tmp:
            target_file = os.path.join(tmp, 'Clip "Quote" [id].mp4')
            with open(target_file, "wb") as f:
                f.write(b"mp4")
            norm_target = os.path.normpath(os.path.abspath(target_file))

            with (
                mock.patch.object(ytdlp_host.sys, "platform", "darwin"),
                mock.patch.dict(os.environ, {"YTDLP_CLIP_PB_NAME": "stale.pb"}, clear=False),
                mock.patch.object(ytdlp_host, "_find_exe", return_value="/usr/bin/osascript"),
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="ok\n", stderr="")) as m_run,
            ):
                out = ytdlp_host._copy_file_to_clipboard(target_file)
                self.assertEqual(out, norm_target)
                m_run.assert_called_once()
                cmd = m_run.call_args[0][0]
                kwargs = m_run.call_args[1]
                self.assertEqual(cmd[:3], ["/usr/bin/osascript", "-l", "JavaScript"])
                jxa_script = cmd[4]
                self.assertIn("pb.clearContents;", jxa_script)
                self.assertNotIn("pb.clearContents()", jxa_script)
                self.assertNotIn(norm_target, jxa_script)
                self.assertNotIn('Clip "Quote"', jxa_script)
                self.assertEqual(kwargs["env"]["YTDLP_CLIP_FILE"], norm_target)
                self.assertNotIn("YTDLP_CLIP_PB_NAME", kwargs["env"])

            with (
                mock.patch.object(ytdlp_host.sys, "platform", "darwin"),
                mock.patch.object(ytdlp_host, "_find_exe", return_value="/usr/bin/osascript"),
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="", stderr="Error -2700")),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    ytdlp_host._copy_file_to_clipboard(target_file)
                self.assertIn("-2700", str(ctx.exception))

    def test_win32_powershell_sta_literal_path_and_no_injection(self):
        with tempfile.TemporaryDirectory(prefix="ytdlp_clip_win_") as tmp:
            tricky_file = os.path.join(tmp, "Bài 'Test' [abc_123] $(calc).mp4")
            with open(tricky_file, "wb") as f:
                f.write(b"win-media")
            norm_target = os.path.normpath(os.path.abspath(tricky_file))
            ps_path = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

            with (
                mock.patch.object(ytdlp_host.sys, "platform", "win32"),
                mock.patch.object(ytdlp_host, "_find_exe", return_value=ps_path),
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="", stderr="")) as m_run,
            ):
                copied = ytdlp_host._copy_file_to_clipboard(tricky_file)
                self.assertEqual(copied, norm_target)
                m_run.assert_called_once()
                cmd = m_run.call_args[0][0]
                kwargs = m_run.call_args[1]

                self.assertEqual(cmd[0], ps_path)
                self.assertIn("-NoProfile", cmd)
                self.assertIn("-NonInteractive", cmd)
                self.assertIn("-Sta", cmd)
                self.assertIn("-Command", cmd)
                ps_script = cmd[cmd.index("-Command") + 1]
                self.assertIn("Test-Path -LiteralPath $p -PathType Leaf", ps_script)
                self.assertIn("[System.Windows.Forms.Clipboard]::SetFileDropList($col)", ps_script)
                for arg in cmd:
                    self.assertNotIn("$(calc)", arg)
                    self.assertNotIn("[abc_123]", arg)
                self.assertEqual(kwargs["env"]["YTDLP_CLIP_FILE"], norm_target)

            # Non-zero PowerShell exit raises RuntimeError
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "win32"),
                mock.patch.object(ytdlp_host, "_find_exe", return_value=ps_path),
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="", stderr="STA thread error")),
            ):
                with self.assertRaises(RuntimeError):
                    ytdlp_host._copy_file_to_clipboard(tricky_file)

            # Missing PowerShell raises RuntimeError
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "win32"),
                mock.patch.object(ytdlp_host, "_find_exe", return_value=None),
            ):
                with self.assertRaises(RuntimeError):
                    ytdlp_host._copy_file_to_clipboard(tricky_file)

    def test_linux_wayland_and_x11_popen_devnull_and_uri_payload(self):
        with tempfile.TemporaryDirectory(prefix="ytdlp_clip_lin_") as tmp:
            tricky_file = os.path.join(tmp, "Bài Hát 'Test' [abc_123].mp4")
            with open(tricky_file, "wb") as f:
                f.write(b"linux-media")
            norm_target = os.path.normpath(os.path.abspath(tricky_file))
            expected_payload = (pathlib.Path(norm_target).as_uri() + "\r\n").encode("utf-8")
            self.assertTrue(expected_payload.startswith(b"file://"))
            self.assertTrue(expected_payload.endswith(b"\r\n"))

            def make_fake_popen(returncodes):
                calls = []
                rc_iter = iter(returncodes)

                def _fake_popen(cmd, **kwargs):
                    proc = mock.MagicMock()
                    written = bytearray()
                    stdin_mock = mock.MagicMock()
                    stdin_mock.write.side_effect = lambda data: written.extend(data)
                    proc.stdin = stdin_mock
                    rc = next(rc_iter)
                    proc.wait.return_value = rc
                    proc.poll.return_value = rc
                    calls.append((cmd, kwargs, written, stdin_mock, proc))
                    return proc

                return calls, _fake_popen

            # 1) Wayland session prefers wl-copy with DEVNULL stdout/stderr and URI\r\n stdin payload
            wl_calls, wl_popen = make_fake_popen([0])
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=False),
                mock.patch.object(
                    ytdlp_host,
                    "_find_exe",
                    side_effect=lambda cands, *_a, **_k: f"/usr/bin/{cands[0]}" if cands[0] in ("wl-copy", "xclip") else None,
                ),
                mock.patch("subprocess.Popen", side_effect=wl_popen),
            ):
                out_wl = ytdlp_host._copy_file_to_clipboard(tricky_file)
                self.assertEqual(out_wl, norm_target)
                self.assertEqual(len(wl_calls), 1)
                cmd, kwargs, written, stdin_mock, proc = wl_calls[0]
                self.assertEqual(cmd, ["/usr/bin/wl-copy", "--type", "text/uri-list"])
                self.assertEqual(kwargs["stdin"], subprocess.PIPE)
                self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
                self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
                self.assertTrue(kwargs["start_new_session"])
                self.assertEqual(bytes(written), expected_payload)
                stdin_mock.close.assert_called_once()
                proc.wait.assert_called_once_with(timeout=4)

            # 2) X11 session (no WAYLAND_DISPLAY) uses xclip with DEVNULL stdout/stderr
            env_no_wayland = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
            x11_calls, x11_popen = make_fake_popen([0])
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch.dict(os.environ, env_no_wayland, clear=True),
                mock.patch.object(
                    ytdlp_host,
                    "_find_exe",
                    side_effect=lambda cands, *_a, **_k: "/usr/bin/xclip" if cands[0] == "xclip" else None,
                ),
                mock.patch("subprocess.Popen", side_effect=x11_popen),
            ):
                out_x11 = ytdlp_host._copy_file_to_clipboard(tricky_file)
                self.assertEqual(out_x11, norm_target)
                self.assertEqual(len(x11_calls), 1)
                cmd, kwargs, written, stdin_mock, proc = x11_calls[0]
                self.assertEqual(cmd, ["/usr/bin/xclip", "-selection", "clipboard", "-t", "text/uri-list", "-i"])
                self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
                self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
                self.assertEqual(bytes(written), expected_payload)
                stdin_mock.close.assert_called_once()

            # 3) Wayland wl-copy failure falls back to xclip
            fb_calls, fb_popen = make_fake_popen([1, 0])
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=False),
                mock.patch.object(
                    ytdlp_host,
                    "_find_exe",
                    side_effect=lambda cands, *_a, **_k: f"/usr/bin/{cands[0]}" if cands[0] in ("wl-copy", "xclip") else None,
                ),
                mock.patch("subprocess.Popen", side_effect=fb_popen),
            ):
                out_fb = ytdlp_host._copy_file_to_clipboard(tricky_file)
                self.assertEqual(out_fb, norm_target)
                self.assertEqual(len(fb_calls), 2)
                self.assertEqual(fb_calls[0][0][0], "/usr/bin/wl-copy")
                self.assertEqual(fb_calls[1][0][0], "/usr/bin/xclip")

            # 4) Missing both wl-copy and xclip raises RuntimeError
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch.object(ytdlp_host, "_find_exe", return_value=None),
            ):
                with self.assertRaises(RuntimeError):
                    ytdlp_host._copy_file_to_clipboard(tricky_file)


class Step3MultiClipTests(unittest.TestCase):
    def test_validate_sections_list_and_create_queued_job(self):
        # 1) Valid multi-sections (dicts, pre-validated strings, None/empty filtering, open-ended final segment)
        secs = ytdlp_host._validate_sections_list([
            {"start": "00:10", "end": "00:25"},
            None,
            {"start": "", "end": ""},
            "*01:00-01:20",
            {"start": "02:30", "end": ""},
        ])
        self.assertEqual(secs, ["*00:10-00:25", "*01:00-01:20", "*02:30-inf"])

        # 2) Exactly 25 segments allowed; >25 rejected
        ok_25 = ytdlp_host._validate_sections_list(
            [{"start": str(i * 10), "end": str(i * 10 + 5)} for i in range(25)]
        )
        self.assertEqual(len(ok_25), 25)
        with self.assertRaises(ValueError) as ctx_cap:
            ytdlp_host._validate_sections_list(
                [{"start": str(i * 10), "end": str(i * 10 + 5)} for i in range(26)]
            )
        self.assertIn("25", str(ctx_cap.exception))

        # 3) Non-final open-ended (-inf) segment rejected
        with self.assertRaises(ValueError):
            ytdlp_host._validate_sections_list([
                {"start": "00:10", "end": ""},
                {"start": "01:00", "end": "01:20"},
            ])
        with self.assertRaises(ValueError):
            ytdlp_host._validate_sections_list(["*10-inf", "*30-45"])

        # 4) Malformed tokens or reversed ranges rejected
        for bad in (
            [{"start": "02:00", "end": "01:00"}],
            ["*bad-range"],
            ["*-"],
            [123],
        ):
            with self.assertRaises(ValueError):
                ytdlp_host._validate_sections_list(bad)

        # 5) Fallback to section_start / section_end when sections empty/None
        self.assertEqual(ytdlp_host._validate_sections_list(None, "00:15", "00:45"), ["*00:15-00:45"])
        self.assertEqual(ytdlp_host._validate_sections_list([], "30", ""), ["*30-inf"])
        self.assertEqual(ytdlp_host._validate_sections_list([{"start": "", "end": ""}], "5", "15"), ["*5-15"])
        self.assertEqual(ytdlp_host._validate_sections_list(None, "", ""), [])
        self.assertEqual(ytdlp_host._validate_sections_list(None, None, None), [])

        # 6) _create_queued_job title decoration, stored_params, split_chapters override, and progress markers
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.dict(ytdlp_host.SETTINGS, {"download_dir": tmp}),
        ):
            multi_job = ytdlp_host._create_queued_job({
                "url": TEST_YT_URL,
                "title": "Highlight Match",
                "sections": [
                    {"start": "00:10", "end": "00:20"},
                    {"start": "01:00", "end": "01:15"},
                    {"start": "02:30", "end": "02:40"},
                ],
                "merge_clips": True,
                "playback_speed": 1.5,
            })
            self.assertEqual(multi_job["title"], "Highlight Match (3 clips) [1.5x]")
            self.assertIsNone(multi_job["params"]["section"])
            self.assertEqual(
                multi_job["params"]["sections"],
                ["*00:10-00:20", "*01:00-01:15", "*02:30-02:40"],
            )
            self.assertTrue(multi_job["params"]["merge_clips"])
            self.assertAlmostEqual(multi_job["section_duration"], 35.0)

            chap_job = ytdlp_host._create_queued_job({
                "url": TEST_YT_URL,
                "title": "Lecture",
                "sections": [{"start": "0", "end": "10"}, {"start": "20", "end": "30"}],
                "split_chapters": True,
            })
            self.assertEqual(chap_job["params"]["sections"], [])
            self.assertIsNone(chap_job["params"]["section"])
            self.assertIn("[Chapters]", chap_job["title"])
            self.assertNotIn("clips)", chap_job["title"])

            # parse_progress_line tracks staged_clip_files deduped in arrival order; public view strips it
            p_job = {"params": {"sections": ["*0-5", "*10-15"]}, "section_duration": 10.0}
            c_second = os.path.join(tmp, "Video [clip 01].mp4")
            c_first = os.path.join(tmp, "Video [clip 02].mp4")
            self.assertTrue(ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{c_second}", p_job))
            self.assertTrue(ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{c_second}", p_job))
            self.assertTrue(ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{c_first}", p_job))
            self.assertEqual(p_job["staged_clip_files"], [c_second, c_first])
            pub = ytdlp_host._job_public_view(p_job)
            self.assertNotIn("staged_clip_files", pub)
            self.assertNotIn("merged_clip_stage_source", pub)

    def test_build_download_args_multi_sections(self):
        tools_mock = {"yt_dlp": "yt-dlp", "aria2c": "aria2c", "ffmpeg": "ffmpeg", "node": None}
        sections = ["*00:05-00:15", "*01:20-01:35", "*03:00-03:10"]
        cmd = ytdlp_host._build_download_args(
            tools=tools_mock,
            url=TEST_YT_URL,
            preset="1080p",
            format_id=None,
            merge_audio=True,
            download_dir="/tmp/dl_multi",
            use_aria2c=True,
            embed_subs=True,
            embed_thumbnail=True,
            sections=sections,
        )
        dl_secs = [cmd[i + 1] for i, tok in enumerate(cmd[:-1]) if tok == "--download-sections"]
        self.assertEqual(dl_secs, sections)
        out_tpl = cmd[cmd.index("-o") + 1]
        self.assertIn(" [clip %(autonumber)02d].%(ext)s", out_tpl)
        self.assertNotIn("--downloader", cmd)
        self.assertIn("protocol^=m3u8", cmd[cmd.index("-f") + 1])

        # clip_gif with multi-sections caps overly long / open-ended segments
        gif_cmd = ytdlp_host._build_download_args(
            tools=tools_mock,
            url=TEST_YT_URL,
            preset="clip_gif",
            format_id=None,
            merge_audio=False,
            download_dir="/tmp/dl_gif_multi",
            use_aria2c=True,
            embed_subs=False,
            sections=["*0-7200", "*120-inf"],
        )
        gif_secs = [gif_cmd[i + 1] for i, tok in enumerate(gif_cmd[:-1]) if tok == "--download-sections"]
        self.assertEqual(gif_secs, ["*0-45", "*120-150"])
        self.assertIn(" [clip %(autonumber)02d].%(ext)s", gif_cmd[gif_cmd.index("-o") + 1])
        self.assertNotIn("--downloader", gif_cmd)

    def test_real_ffmpeg_download_worker_multi_clip_merge_speed_and_split(self):
        tools_real = ytdlp_host.discover_tools()
        ffmpeg = tools_real.get("ffmpeg")
        ffprobe = tools_real.get("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg and ffprobe required for real multi-clip highlight tests")

        def make_synth_mp4(out_path: str, duration: float, freq: int, size: str = "320x180") -> None:
            subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"testsrc=size={size}:rate=24:duration={duration}",
                    "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={duration}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-tag:v", "avc1",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    out_path,
                ],
                check=True,
                capture_output=True,
            )

        with (
            tempfile.TemporaryDirectory(prefix="ytdlp_step3_mc_") as tmp,
            mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(ytdlp_host, "_emit_job") as m_emit,
            mock.patch.object(
                ytdlp_host,
                "discover_tools",
                return_value={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": ffmpeg, "ffprobe": ffprobe},
            ),
        ):
            # 1) merge_clips=True -> 1 merged playable MP4 with combined duration ~sum of 3 clips (0.8 + 1.0 + 1.2 = 3.0s)
            dir_merged = os.path.join(tmp, "out_merged")
            os.makedirs(dir_merged, exist_ok=True)
            clip_specs = [
                ("Demo Multi [vid1] [clip 01].mp4", 0.8, 330),
                ("Demo Multi [vid1] [clip 02].mp4", 1.0, 440),
                ("Demo Multi [vid1] [clip 03].mp4", 1.2, 660),
            ]

            def fake_ytdlp_3clips(_jid, j_obj, cmd, _env):
                self.assertIn(" [clip %(autonumber)02d].%(ext)s", cmd[cmd.index("-o") + 1])
                for fname, dur, freq in clip_specs:
                    fp = os.path.join(j_obj["stage_dir"], fname)
                    make_synth_mp4(fp, dur, freq)
                    ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{fp}", j_obj)
                return 0, ""

            with mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_ytdlp_3clips):
                j_merge = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "title": "Demo Multi",
                    "preset": "best_mp4",
                    "download_dir": dir_merged,
                    "sections": [
                        {"start": "10", "end": "10.8"},
                        {"start": "30", "end": "31.0"},
                        {"start": "50", "end": "51.2"},
                    ],
                    "merge_clips": True,
                })
                ytdlp_host._download_worker(j_merge["id"])

            done_merge = ytdlp_host.JOBS[j_merge["id"]]
            self.assertEqual(done_merge["status"], "completed", done_merge)
            self.assertEqual(done_merge["filename"], "Demo Multi [vid1] [Highlight].mp4")
            self.assertNotIn("staged_clip_files", done_merge)
            self.assertNotIn("merged_clip_stage_source", done_merge)
            emitted_codes = [c.args[0].get("status_code") for c in m_emit.call_args_list]
            self.assertIn("merging_clips", emitted_codes)

            merged_files = [fn for fn in os.listdir(dir_merged) if not fn.startswith(".")]
            self.assertEqual(merged_files, ["Demo Multi [vid1] [Highlight].mp4"])
            self.assertEqual([fn for fn in os.listdir(dir_merged) if fn.startswith(".ytdlp_stage_")], [])
            probed_merge = ytdlp_host._read_ffprobe(ffprobe, done_merge["final_file"])
            dur_merge = float((probed_merge.get("format") or {}).get("duration") or 0.0)
            self.assertGreater(dur_merge, 2.6)
            self.assertLess(dur_merge, 3.4)
            stream_types = {st.get("codec_type") for st in (probed_merge.get("streams") or [])}
            self.assertIn("video", stream_types)
            self.assertIn("audio", stream_types)

            # 2) merge_clips=True + playback_speed=1.5 + Pause/Resume checkpoint after concat (~3.0s / 1.5 = ~2.0s)
            dir_speed = os.path.join(tmp, "out_speed")
            os.makedirs(dir_speed, exist_ok=True)
            ytdlp_speed_calls = []

            def fake_ytdlp_speed_clips(_jid, j_obj, _cmd, _env):
                ytdlp_speed_calls.append(1)
                for idx, (dur, freq) in enumerate([(0.9, 330), (0.9, 440), (1.2, 550)], start=1):
                    fp = os.path.join(j_obj["stage_dir"], f"Speed Highlight [vid2] [clip {idx:02d}].mp4")
                    make_synth_mp4(fp, dur, freq)
                    ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{fp}", j_obj)
                return 0, ""

            real_speed_staged = ytdlp_host._speed_staged_media
            speed_calls = []

            def pause_first_speed_then_ok(job_obj, jid, tok, *args, **kwargs):
                speed_calls.append(1)
                if len(speed_calls) == 1:
                    with ytdlp_host.STATE_LOCK:
                        ytdlp_host.PAUSED_JOBS.add(jid)
                    return "paused", "Speed conversion paused."
                return real_speed_staged(job_obj, jid, tok, *args, **kwargs)

            with (
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_ytdlp_speed_clips),
                mock.patch.object(ytdlp_host, "_speed_staged_media", side_effect=pause_first_speed_then_ok),
            ):
                j_spd = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "title": "Speed Highlight",
                    "preset": "best_mp4",
                    "download_dir": dir_speed,
                    "sections": [
                        {"start": "0", "end": "0.9"},
                        {"start": "5", "end": "5.9"},
                        {"start": "10", "end": "11.2"},
                    ],
                    "merge_clips": True,
                    "playback_speed": 1.5,
                })
                ytdlp_host._download_worker(j_spd["id"])
                paused_spd = ytdlp_host.JOBS[j_spd["id"]]
                self.assertEqual(paused_spd["status"], "paused", paused_spd)
                self.assertTrue(os.path.isfile(paused_spd["merged_clip_stage_source"]))

                # Resume: must not re-run yt-dlp or fail when individual clips were already merged
                paused_spd["status"] = "queued"
                ytdlp_host._download_worker(j_spd["id"])

            done_spd = ytdlp_host.JOBS[j_spd["id"]]
            self.assertEqual(done_spd["status"], "completed", done_spd)
            self.assertEqual(len(ytdlp_speed_calls), 1)
            self.assertEqual(len(speed_calls), 2)
            self.assertEqual(done_spd["filename"], "Speed Highlight [vid2] [Highlight] [1.5x].mp4")
            probed_spd = ytdlp_host._read_ffprobe(ffprobe, done_spd["final_file"])
            dur_spd = float((probed_spd.get("format") or {}).get("duration") or 0.0)
            self.assertGreater(dur_spd, 1.6)
            self.assertLess(dur_spd, 2.4)

            # 3) merge_clips=False -> all 3 separate .mp4 files finalized in target_dir (even under conflict_policy="skip")
            dir_split = os.path.join(tmp, "out_split")
            os.makedirs(dir_split, exist_ok=True)

            def fake_ytdlp_split_clips(_jid, j_obj, _cmd, _env):
                for idx, (dur, freq) in enumerate([(0.7, 300), (0.8, 400), (0.9, 500)], start=1):
                    fp = os.path.join(j_obj["stage_dir"], f"Split Multi [vid3] [clip {idx:02d}].mp4")
                    make_synth_mp4(fp, dur, freq)
                    ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{fp}", j_obj)
                return 0, ""

            with mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_ytdlp_split_clips):
                j_split = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "title": "Split Multi",
                    "preset": "best_mp4",
                    "download_dir": dir_split,
                    "conflict_policy": "skip",
                    "sections": [
                        {"start": "1", "end": "1.7"},
                        {"start": "4", "end": "4.8"},
                        {"start": "8", "end": "8.9"},
                    ],
                    "merge_clips": False,
                })
                ytdlp_host._download_worker(j_split["id"])

            done_split = ytdlp_host.JOBS[j_split["id"]]
            self.assertEqual(done_split["status"], "completed", done_split)
            split_files = sorted(fn for fn in os.listdir(dir_split) if not fn.startswith("."))
            self.assertEqual(
                split_files,
                [
                    "Split Multi [vid3] - Clip 01.mp4",
                    "Split Multi [vid3] - Clip 02.mp4",
                    "Split Multi [vid3] - Clip 03.mp4",
                ],
            )
            for fn in split_files:
                prb = ytdlp_host._read_ffprobe(ffprobe, os.path.join(dir_split, fn))
                self.assertGreater(float((prb.get("format") or {}).get("duration") or 0.0), 0.5)
            self.assertEqual([fn for fn in os.listdir(dir_split) if fn.startswith(".ytdlp_stage_")], [])

            # 4) Mixed-resolution fallback concat + clip_gif multi-clip highlight -> combined animated .gif
            dir_gif = os.path.join(tmp, "out_gif_multi")
            os.makedirs(dir_gif, exist_ok=True)

            def fake_ytdlp_gif_clips(_jid, j_obj, _cmd, _env):
                c1 = os.path.join(j_obj["stage_dir"], "Gif Reel [vid4] [clip 01].mp4")
                c2 = os.path.join(j_obj["stage_dir"], "Gif Reel [vid4] [clip 02].mp4")
                make_synth_mp4(c1, 0.6, 330, size="320x180")
                make_synth_mp4(c2, 0.6, 550, size="480x270")
                ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{c1}", j_obj)
                ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{c2}", j_obj)
                return 0, ""

            with mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_ytdlp_gif_clips):
                j_gif = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "title": "Gif Reel",
                    "preset": "clip_gif",
                    "download_dir": dir_gif,
                    "sections": [
                        {"start": "2", "end": "2.6"},
                        {"start": "6", "end": "6.6"},
                    ],
                    "merge_clips": True,
                })
                ytdlp_host._download_worker(j_gif["id"])

            done_gif = ytdlp_host.JOBS[j_gif["id"]]
            self.assertEqual(done_gif["status"], "completed", done_gif)
            self.assertEqual(done_gif["filename"], "Gif Reel [vid4] [Highlight].gif")
            self.assertTrue(os.path.isfile(done_gif["final_file"]))
            with open(done_gif["final_file"], "rb") as gf:
                self.assertEqual(gf.read(6), b"GIF89a")

    def test_real_ffmpeg_audio_multiclip_order_and_cleanup(self):
        tools_real = ytdlp_host.discover_tools()
        ffmpeg = tools_real.get("ffmpeg")
        ffprobe = tools_real.get("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg and ffprobe required for audio multi-clip test")

        with (
            tempfile.TemporaryDirectory(prefix="ytdlp_step3_aud_") as tmp,
            mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(
                ytdlp_host,
                "discover_tools",
                return_value={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": ffmpeg, "ffprobe": ffprobe},
            ),
        ):
            def fake_audio_clips(_jid, j_obj, _cmd, _env):
                # Deliberately name first clip 'z_' and second 'a_' to prove FINAL_FILE_MARKER arrival order wins
                p_first = os.path.join(j_obj["stage_dir"], "z_Podcast [aud1] [clip 01].mp3")
                p_second = os.path.join(j_obj["stage_dir"], "a_Podcast [aud1] [clip 02].mp3")
                for fp, dur, sr in [(p_first, 0.8, 44100), (p_second, 0.9, 48000)]:
                    subprocess.run(
                        [
                            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={sr}:duration={dur}",
                            "-c:a", "libmp3lame", "-q:a", "4", fp,
                        ],
                        check=True,
                        capture_output=True,
                    )
                    ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{fp}", j_obj)
                return 0, ""

            with mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_audio_clips):
                j_aud = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "title": "Podcast",
                    "preset": "audio_mp3",
                    "download_dir": tmp,
                    "sections": [{"start": "30", "end": "30.8"}, {"start": "5", "end": "5.9"}],
                    "merge_clips": True,
                })
                ytdlp_host._download_worker(j_aud["id"])

            done_aud = ytdlp_host.JOBS[j_aud["id"]]
            self.assertEqual(done_aud["status"], "completed", done_aud)
            self.assertEqual(done_aud["filename"], "z_Podcast [aud1] [Highlight].mp3")
            prb_aud = ytdlp_host._read_ffprobe(ffprobe, done_aud["final_file"])
            dur_aud = float((prb_aud.get("format") or {}).get("duration") or 0.0)
            self.assertGreater(dur_aud, 1.4)
            self.assertLess(dur_aud, 2.1)

            # _cleanup_partial_files clears staged_clip_files & merged_clip_stage_source on non-completed jobs
            dirty_stage = os.path.join(tmp, ".ytdlp_stage_dirty1")
            os.makedirs(dirty_stage, exist_ok=True)
            dirty_job = {
                "id": "dirty1",
                "status": "cancelled",
                "download_dir": tmp,
                "stage_dir": dirty_stage,
                "staged_clip_files": [os.path.join(dirty_stage, "a.mp4")],
                "merged_clip_stage_source": os.path.join(dirty_stage, "m.mp4"),
            }
            ytdlp_host._cleanup_partial_files(dirty_job)
            self.assertNotIn("staged_clip_files", dirty_job)
            self.assertNotIn("merged_clip_stage_source", dirty_job)
            self.assertFalse(os.path.exists(dirty_stage))

    def test_step3_multiclip_adversarial_regressions(self):
        tools_real = ytdlp_host.discover_tools()
        ffmpeg = tools_real.get("ffmpeg")
        ffprobe = tools_real.get("ffprobe")

        with (
            tempfile.TemporaryDirectory(prefix="ytdlp_step3_adv_") as tmp,
            mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "PAUSED_JOBS", set()),
            mock.patch.object(ytdlp_host, "CANCELLED_JOBS", set()),
            mock.patch.object(ytdlp_host, "REMOVED_JOBS", set()),
            mock.patch.object(ytdlp_host, "RUNNING_JOB_IDS", set()),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(ytdlp_host, "_emit_job"),
        ):
            # 1) Leftover .ytdlp_* / .tmp scratch files ignored by _collect_staged_files & cleaned by _concat_staged_clips
            work_dir = os.path.join(tmp, ".ytdlp_stage_scratch")
            os.makedirs(work_dir, exist_ok=True)
            c1 = os.path.join(work_dir, "Match [clip 01].mp4")
            c2 = os.path.join(work_dir, "Match [clip 02].mp4")
            leftover_cnorm = os.path.join(work_dir, ".ytdlp_cnorm_0001.ts")
            leftover_concat = os.path.join(work_dir, ".ytdlp_concat_out_abc.mp4")
            leftover_tmp = os.path.join(work_dir, "Match.mp4.tmp")
            leftover_txt = os.path.join(work_dir, "concat_clips.txt")
            leftover_norm_txt = os.path.join(work_dir, "concat_clips_norm.txt")
            for sp in (leftover_cnorm, leftover_concat, leftover_tmp, leftover_txt, leftover_norm_txt):
                with open(sp, "wb") as f:
                    f.write(b"stale-scratch")

            if ffmpeg and ffprobe:
                for cp, dur, freq in ((c1, 0.5, 330), (c2, 0.6, 440)):
                    subprocess.run(
                        [
                            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                            "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=24:duration={dur}",
                            "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={dur}",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-tag:v", "avc1",
                            "-c:a", "aac", "-b:a", "128k",
                            cp,
                        ],
                        check=True,
                        capture_output=True,
                    )
            else:
                for cp in (c1, c2):
                    with open(cp, "wb") as f:
                        f.write(b"clip-bytes")

            collected = ytdlp_host._collect_staged_files(work_dir)
            collected_media = [p for p in collected if not p.lower().endswith(ytdlp_host.SIDECAR_MEDIA_SKIP_EXTS)]
            self.assertEqual(sorted(collected_media), sorted([os.path.realpath(c1), os.path.realpath(c2)]))

            if ffmpeg and ffprobe:
                concat_job = {"id": "adv_concat", "status": "running", "preset": "best_mp4"}
                ytdlp_host.JOBS["adv_concat"] = concat_job
                ytdlp_host.WORKER_TOKENS["adv_concat"] = "tok_adv"
                res_st, res_out = ytdlp_host._concat_staged_clips(
                    job=concat_job,
                    job_id="adv_concat",
                    my_token="tok_adv",
                    ffmpeg_exe=ffmpeg,
                    ffprobe_exe=ffprobe,
                    work_dir=work_dir,
                    clip_files=[c1, c2],
                    merged_out_base=os.path.join(work_dir, "Match [Highlight]"),
                    is_audio=False,
                )
                self.assertEqual(res_st, "ok", res_out)
                self.assertTrue(os.path.isfile(res_out))
            else:
                concat_job = {"id": "adv_concat", "status": "running", "preset": "best_mp4"}
                ytdlp_host.JOBS["adv_concat"] = concat_job
                ytdlp_host.WORKER_TOKENS["adv_concat"] = "tok_adv"
                with mock.patch.object(ytdlp_host, "_run_concat_ffmpeg_step", return_value=(1, "mock stop")):
                    ytdlp_host._concat_staged_clips(
                        job=concat_job,
                        job_id="adv_concat",
                        my_token="tok_adv",
                        ffmpeg_exe="ffmpeg",
                        ffprobe_exe=None,
                        work_dir=work_dir,
                        clip_files=[c1, c2],
                        merged_out_base=os.path.join(work_dir, "Match [Highlight]"),
                        is_audio=False,
                    )
            for gone in (leftover_cnorm, leftover_concat, leftover_txt, leftover_norm_txt):
                self.assertFalse(os.path.exists(gone), gone)

            # 1b) _download_worker persists staged_clip_files before _concat_staged_clips & resets before primary attempt
            dir_pause_concat = os.path.join(tmp, "out_pause_concat")
            os.makedirs(dir_pause_concat, exist_ok=True)
            dl_calls_pc = []

            def fake_ytdlp_no_marker(_jid, j_obj, _cmd, _env):
                dl_calls_pc.append(list(j_obj.get("staged_clip_files") or []))
                for idx in (1, 2):
                    fp = os.path.join(j_obj["stage_dir"], f"NoMark [clip {idx:02d}].mp4")
                    with open(fp, "wb") as f:
                        f.write(b"clip-data")
                return 0, ""

            concat_attempts = []

            def pause_then_merge(job, job_id, my_token, ffmpeg_exe, ffprobe_exe, work_dir, clip_files, merged_out_base, is_audio, env=None):
                concat_attempts.append(list(clip_files))
                if len(concat_attempts) == 1:
                    with ytdlp_host.STATE_LOCK:
                        ytdlp_host.PAUSED_JOBS.add(job_id)
                    return "paused", "Paused during concat"
                out_m = f"{merged_out_base}.mp4"
                with open(out_m, "wb") as f:
                    f.write(b"merged-bytes")
                with ytdlp_host.STATE_LOCK:
                    jref = ytdlp_host.JOBS[job_id]
                    jref["final_file"] = out_m
                    jref["filename"] = os.path.basename(out_m)
                    jref["merged_clip_stage_source"] = out_m
                    jref["staged_clip_files"] = []
                return "ok", out_m

            with (
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}),
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_ytdlp_no_marker),
                mock.patch.object(ytdlp_host, "_concat_staged_clips", side_effect=pause_then_merge),
                mock.patch.object(ytdlp_host, "_ensure_quicktime_mp4_compat_batch", return_value=("ok", "")),
            ):
                j_pc = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "title": "NoMark",
                    "preset": "best_mp4",
                    "download_dir": dir_pause_concat,
                    "sections": [{"start": "0", "end": "5"}, {"start": "10", "end": "15"}],
                    "merge_clips": True,
                })
                j_pc["staged_clip_files"] = ["/stale/preexisting.mp4"]
                ytdlp_host._download_worker(j_pc["id"])
                paused_pc = ytdlp_host.JOBS[j_pc["id"]]
                self.assertEqual(dl_calls_pc, [[]])
                self.assertEqual(paused_pc["status"], "paused")
                self.assertEqual(len(paused_pc.get("staged_clip_files") or []), 2)

                ytdlp_host.handle_resume_download(j_pc["id"])
                ytdlp_host._download_worker(j_pc["id"])
                done_pc = ytdlp_host.JOBS[j_pc["id"]]
                self.assertEqual(done_pc["status"], "completed")
                self.assertEqual(len(dl_calls_pc), 1)
                self.assertEqual(len(concat_attempts), 2)

            # 2a) Failed multi-clip job clears staged_clip_files / merged_clip_stage_source & stale files on retry
            fail_dl = os.path.join(tmp, "out_fail_retry")
            fail_stage = os.path.join(fail_dl, ".ytdlp_stage_failmc")
            os.makedirs(fail_stage, exist_ok=True)
            fc1 = os.path.join(fail_stage, "Fail [clip 01].mp4")
            fc2 = os.path.join(fail_stage, "Fail [clip 02].mp4")
            f_merged = os.path.join(fail_stage, "Fail [Highlight].mp4")
            f_gif = os.path.join(fail_stage, "Fail [Highlight].gif")
            for fp in (fc1, fc2, f_merged, f_gif):
                with open(fp, "wb") as f:
                    f.write(b"stale")
            ytdlp_host.JOBS["fail_mc"] = {
                "id": "fail_mc",
                "url": TEST_YT_URL,
                "status": "failed",
                "stage": "error",
                "progress": 80.0,
                "download_dir": fail_dl,
                "stage_dir": fail_stage,
                "final_file": f_merged,
                "temp_files": [fc1],
                "staged_clip_files": [fc1, fc2],
                "merged_clip_stage_source": f_merged,
                "gif_stage_source": f_gif,
                "speed_stage_sources": [f_merged],
                "params": {"url": TEST_YT_URL, "sections": ["*0-5", "*10-15"]},
            }
            ytdlp_host.handle_resume_download("fail_mc")
            retried = ytdlp_host.JOBS["fail_mc"]
            self.assertEqual(retried["status"], "queued")
            self.assertEqual(retried["progress"], 0.0)
            self.assertIsNone(retried["final_file"])
            for k in ("staged_clip_files", "merged_clip_stage_source", "gif_stage_source", "speed_stage_sources"):
                self.assertNotIn(k, retried)
            for fp in (fc1, fc2, f_merged, f_gif):
                self.assertFalse(os.path.exists(fp), fp)

            # 2b) Cancelled job pops staging keys from JOBS[job_id] in handle_cancel_download & _download_worker
            can_dl = os.path.join(tmp, "out_cancel_keys")
            can_stage = os.path.join(can_dl, ".ytdlp_stage_canmc")
            os.makedirs(can_stage, exist_ok=True)
            part_fp = os.path.join(can_dl, "direct_part.mp4.part")
            with open(part_fp, "wb") as f:
                f.write(b"part")
            ytdlp_host.JOBS["can_mc"] = {
                "id": "can_mc",
                "url": TEST_YT_URL,
                "status": "paused",
                "stage": "paused",
                "progress": 40.0,
                "download_dir": can_dl,
                "stage_dir": None,
                "final_file": "/tmp/stale.mp4",
                "temp_files": [os.path.join(can_dl, "direct_part.mp4")],
                "staged_clip_files": [os.path.join(can_stage, "c1.mp4")],
                "merged_clip_stage_source": os.path.join(can_stage, "m.mp4"),
                "gif_stage_source": os.path.join(can_stage, "g.gif"),
                "speed_stage_sources": [os.path.join(can_stage, "m.mp4")],
                "params": {"url": TEST_YT_URL, "sections": ["*0-5", "*10-15"]},
            }
            ytdlp_host.handle_cancel_download("can_mc")
            can_job = ytdlp_host.JOBS["can_mc"]
            self.assertEqual(can_job["status"], "cancelled")
            self.assertIsNone(can_job["final_file"])
            self.assertEqual(can_job["temp_files"], [])
            self.assertFalse(os.path.exists(part_fp))
            for k in ("staged_clip_files", "merged_clip_stage_source", "gif_stage_source", "speed_stage_sources"):
                self.assertNotIn(k, can_job)

            def fake_ytdlp_then_cancel(jid, j_obj, _cmd, _env):
                fp = os.path.join(j_obj["stage_dir"], "Cancelled [clip 01].mp4")
                with open(fp, "wb") as f:
                    f.write(b"clip1")
                ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{fp}", j_obj)
                with ytdlp_host.STATE_LOCK:
                    j_obj["merged_clip_stage_source"] = fp
                    ytdlp_host.CANCELLED_JOBS.add(jid)
                return 1, ""

            with (
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": None}),
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_ytdlp_then_cancel),
            ):
                j_wcan = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "title": "Cancelled",
                    "preset": "best_mp4",
                    "download_dir": can_dl,
                    "sections": [{"start": "0", "end": "5"}, {"start": "10", "end": "15"}],
                })
                ytdlp_host._download_worker(j_wcan["id"])
                wcan_job = ytdlp_host.JOBS[j_wcan["id"]]
                self.assertEqual(wcan_job["status"], "cancelled")
                self.assertIsNone(wcan_job["final_file"])
                self.assertEqual(wcan_job["temp_files"], [])
                self.assertIsNone(wcan_job["stage_dir"])
                for k in ("staged_clip_files", "merged_clip_stage_source", "gif_stage_source", "speed_stage_sources"):
                    self.assertNotIn(k, wcan_job)

            # 3) parse_progress_line: clip_gif multi-clip capped durations & partial multi-clip ALREADY_DOWNLOADED_RE
            gif_p_job = {
                "preset": "clip_gif",
                "params": {"preset": "clip_gif", "sections": ["*0-7200", "*120-inf"]},
                "section_duration": 75.0,
                "staged_clip_files": [],
            }
            self.assertTrue(ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{tmp}/g1.mp4", gif_p_job))
            self.assertTrue(
                ytdlp_host.parse_progress_line(
                    "frame=  120 fps=30 q=28.0 size=     512kB time=00:00:15.00 bitrate= 279.6kbits/s speed=2.0x",
                    gif_p_job,
                )
            )
            self.assertAlmostEqual(gif_p_job["progress"], 80.0, places=1)
            self.assertEqual(gif_p_job["status_code"], "clipping")
            self.assertEqual(gif_p_job["status_args"]["cur"], "01:00")
            self.assertEqual(gif_p_job["status_args"]["tot"], "01:15")

            mc_already_job = {
                "params": {"sections": ["*0-10", "*20-30", "*40-50"]},
                "staged_clip_files": [],
            }
            self.assertTrue(ytdlp_host.parse_progress_line(f"[download] {tmp}/c1.mp4 has already been downloaded", mc_already_job))
            self.assertEqual(mc_already_job["stage"], "clipping")
            self.assertEqual(mc_already_job["status_code"], "clipping_multi")
            self.assertAlmostEqual(mc_already_job["progress"], 33.3, places=1)
            self.assertEqual(mc_already_job["status_args"], {"cur": 1, "tot": 3, "pct": "33.3"})
            self.assertFalse(mc_already_job.get("saw_already_exists"))

            self.assertTrue(ytdlp_host.parse_progress_line(f"[download] {tmp}/c2.mp4 has already been downloaded", mc_already_job))
            self.assertEqual(mc_already_job["status_code"], "clipping_multi")
            self.assertAlmostEqual(mc_already_job["progress"], 66.7, places=1)
            self.assertFalse(mc_already_job.get("saw_already_exists"))

            self.assertTrue(ytdlp_host.parse_progress_line(f"[download] {tmp}/c3.mp4 has already been downloaded", mc_already_job))
            self.assertEqual(mc_already_job["status_code"], "already_exists")
            self.assertEqual(mc_already_job["progress"], 100.0)
            self.assertTrue(mc_already_job.get("saw_already_exists"))


class Step4ProductivityAndLiveTests(unittest.TestCase):
    def test_settings_persistence_and_folder_rules_sanitization(self):
        for k, expected in (
            ("duplicate_guard", True),
            ("smart_folder_routing", False),
            ("folder_rules", []),
            ("loudnorm_lufs", False),
            ("trim_silence", False),
        ):
            self.assertIn(k, ytdlp_host.DEFAULT_SETTINGS)
            self.assertEqual(ytdlp_host.DEFAULT_SETTINGS[k], expected)

        # Sanitization & adversarial traversal rejection + 30-rule cap + deduplication
        raw_rules = [
            {"domain": "*.Music.YouTube.COM ", "subdir": "Music/YT/Audio/Extra"},
            {"domain": "music.youtube.com", "subdir": "DuplicateDomainIgnored"},
            {"domain": "bad domain.com", "subdir": "Bad"},
            {"domain": "bad\nctrl.com", "subdir": "Bad"},
            {"domain": "https://evil.com", "subdir": "Bad"},
            {"domain": "", "subdir": "EmptyDom"},
            {"domain": "trav1.com", "subdir": "../../etc"},
            {"domain": "trav2.com", "subdir": "sub/../escape"},
            {"domain": "trav3.com", "subdir": "."},
            {"domain": "trav4.com", "subdir": ".."},
            {"domain": "abs1.com", "subdir": "/etc/passwd"},
            {"domain": "abs2.com", "subdir": r"\Windows\System32"},
            {"domain": "drv1.com", "subdir": r"C:\Users\Admin"},
            {"domain": "drv2.com", "subdir": "D:/Music"},
            {"domain": "con.com", "subdir": "CON/Aux*Name?"},
            {"domain": "a" * 140 + ".com", "subdir": "LongDom"},
        ]
        for i in range(40):
            raw_rules.append({"domain": f"site{i:02d}.example", "subdir": f"Bucket_{i:02d}"})

        clean = ytdlp_host._sanitize_folder_rules(raw_rules)
        self.assertEqual(len(clean), 30)
        self.assertEqual(clean[0], {"domain": "music.youtube.com", "subdir": "Music/YT/Audio"})
        self.assertEqual(clean[1], {"domain": "con.com", "subdir": "_CON/Aux_Name_"})
        self.assertLessEqual(len(clean[2]["domain"]), 120)
        self.assertEqual(clean[2]["subdir"], "LongDom")
        for r in clean:
            self.assertNotIn("..", r["subdir"])
            self.assertFalse(r["subdir"].startswith(("/", "\\")))

        # Persistence across update_settings, import_settings, export_settings, and load_state()
        orig_settings = copy.deepcopy(ytdlp_host.SETTINGS)
        orig_jobs = copy.deepcopy(ytdlp_host.JOBS)
        with tempfile.TemporaryDirectory(prefix="ytdlp_step4_cfg_") as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            jobs_path = os.path.join(tmp, "jobs_state.json")
            tomb_path = os.path.join(tmp, "jobs_deletions.json")
            with (
                mock.patch.object(ytdlp_host, "CONFIG_PATH", cfg_path),
                mock.patch.object(ytdlp_host, "JOBS_STATE_PATH", jobs_path),
                mock.patch.object(ytdlp_host, "JOBS_TOMBSTONES_PATH", tomb_path),
                mock.patch.object(ytdlp_host, "_schedule_queue"),
                mock.patch.object(ytdlp_host, "send_msg") as m_send,
                mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
            ):
                upd = ytdlp_host.handle_request({
                    "action": "update_settings",
                    "settings": {
                        "download_dir": tmp,
                        "duplicate_guard": "false",
                        "smart_folder_routing": "true",
                        "folder_rules": [
                            {"domain": "*.vimeo.com", "subdir": "Refs/Vimeo"},
                            {"domain": "bad.com", "subdir": "../escape"},
                        ],
                        "loudnorm_lufs": "true",
                        "trim_silence": 1,
                    },
                })
                self.assertFalse(upd["settings"]["duplicate_guard"])
                self.assertTrue(upd["settings"]["smart_folder_routing"])
                self.assertEqual(upd["settings"]["folder_rules"], [{"domain": "vimeo.com", "subdir": "Refs/Vimeo"}])
                self.assertTrue(upd["settings"]["loudnorm_lufs"])
                self.assertTrue(upd["settings"]["trim_silence"])

                imp = ytdlp_host.handle_request({
                    "action": "import_settings",
                    "settings": {
                        "duplicate_guard": True,
                        "smart_folder_routing": False,
                        "folder_rules": [{"domain": "twitch.tv", "subdir": "Streams"}],
                        "loudnorm_lufs": False,
                        "trim_silence": True,
                    },
                })
                self.assertTrue(imp["settings"]["duplicate_guard"])
                self.assertFalse(imp["settings"]["smart_folder_routing"])
                self.assertEqual(imp["settings"]["folder_rules"], [{"domain": "twitch.tv", "subdir": "Streams"}])
                self.assertFalse(imp["settings"]["loudnorm_lufs"])
                self.assertTrue(imp["settings"]["trim_silence"])
                m_send.assert_called_once()

                ytdlp_host.SETTINGS.clear()
                ytdlp_host.SETTINGS.update(copy.deepcopy(ytdlp_host.DEFAULT_SETTINGS))
                ytdlp_host.load_state()
                self.assertTrue(ytdlp_host.SETTINGS["duplicate_guard"])
                self.assertFalse(ytdlp_host.SETTINGS["smart_folder_routing"])
                self.assertEqual(ytdlp_host.SETTINGS["folder_rules"], [{"domain": "twitch.tv", "subdir": "Streams"}])
                self.assertFalse(ytdlp_host.SETTINGS["loudnorm_lufs"])
                self.assertTrue(ytdlp_host.SETTINGS["trim_silence"])
        ytdlp_host.SETTINGS.clear()
        ytdlp_host.SETTINGS.update(orig_settings)
        ytdlp_host.JOBS.clear()
        ytdlp_host.JOBS.update(orig_jobs)

    def test_duplicate_guard_youtube_normalization_deleted_file_and_force(self):
        yt_id = "jNQXAC9IVRw"
        for u in (
            f"https://www.youtube.com/watch?v={yt_id}&t=30s&si=abc",
            f"https://m.youtube.com/watch?v={yt_id}",
            f"https://music.youtube.com/watch?v={yt_id}&list=PL123",
            f"https://youtu.be/{yt_id}?si=xyz",
            f"https://www.youtube.com/shorts/{yt_id}?feature=share",
            f"https://www.youtube.com/live/{yt_id}?feature=share",
        ):
            self.assertEqual(ytdlp_host._extract_canonical_media_target(u), f"yt:{yt_id}", u)

        non_yt = "https://vimeo.com/123456789"
        self.assertEqual(ytdlp_host._extract_canonical_media_target(non_yt), ytdlp_host._url_fingerprint(non_yt))

        k1 = ytdlp_host._compute_job_dedup_key(f"https://youtu.be/{yt_id}", "best_mp4", None, [], False, None)
        k2 = ytdlp_host._compute_job_dedup_key(f"https://www.youtube.com/watch?v={yt_id}&t=5", "best_mp4", None, [], False, 1.0)
        k_diff = ytdlp_host._compute_job_dedup_key(f"https://youtu.be/{yt_id}", "720p", None, [], False, None)
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, k_diff)

        with (
            tempfile.TemporaryDirectory(prefix="ytdlp_step4_dup_") as tmp,
            mock.patch.dict(ytdlp_host.SETTINGS, {"download_dir": tmp, "duplicate_guard": True}),
            mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
        ):
            # 1) Active queued job blocks same video via different YouTube URL form
            r1 = ytdlp_host.handle_start_download({
                "url": f"https://www.youtube.com/watch?v={yt_id}&t=10",
                "preset": "best_mp4",
                "download_dir": tmp,
            })
            self.assertIn("job", r1)
            j1_id = r1["job"]["id"]
            self.assertEqual(ytdlp_host.JOBS[j1_id]["dedup_key"], k1)

            dup_active = ytdlp_host.handle_start_download({
                "url": f"https://youtu.be/{yt_id}",
                "preset": "best_mp4",
                "download_dir": tmp,
            })
            self.assertTrue(dup_active.get("duplicate"))
            self.assertEqual(dup_active.get("duplicate_reason"), "active")
            self.assertEqual(dup_active["existing_job"]["id"], j1_id)
            self.assertEqual(len(ytdlp_host.JOBS), 1)

            # 2) Completed job with existing non-empty file triggers duplicate
            out_fp = os.path.join(tmp, "Me at the zoo.mp4")
            with open(out_fp, "wb") as f:
                f.write(b"real-video-bytes")
            ytdlp_host.JOBS[j1_id]["status"] = "completed"
            ytdlp_host.JOBS[j1_id]["final_file"] = out_fp
            # Also verify fallback computation when an older job lacks dedup_key
            ytdlp_host.JOBS[j1_id].pop("dedup_key", None)

            dup_done = ytdlp_host.handle_start_download({
                "url": f"https://www.youtube.com/shorts/{yt_id}",
                "preset": "best_mp4",
                "download_dir": tmp,
            })
            self.assertTrue(dup_done.get("duplicate"))
            self.assertEqual(dup_done.get("duplicate_reason"), "completed")
            self.assertEqual(dup_done["existing_job"]["id"], j1_id)

            # 3) force_duplicate=True bypasses guard cleanly
            forced = ytdlp_host.handle_start_download({
                "url": f"https://youtu.be/{yt_id}",
                "preset": "best_mp4",
                "download_dir": tmp,
                "force_duplicate": True,
            })
            self.assertIn("job", forced)
            self.assertNotIn("duplicate", forced)
            ytdlp_host.JOBS.pop(forced["job"]["id"], None)

            # 4) Deleted output file does NOT trigger false duplicate
            os.remove(out_fp)
            r_after_del = ytdlp_host.handle_start_download({
                "url": f"https://youtu.be/{yt_id}",
                "preset": "best_mp4",
                "download_dir": tmp,
            })
            self.assertIn("job", r_after_del)
            self.assertNotIn("duplicate", r_after_del)

            # 5) duplicate_guard=False disables blocking even for active jobs
            with mock.patch.dict(ytdlp_host.SETTINGS, {"duplicate_guard": False}):
                r_off = ytdlp_host.handle_start_download({
                    "url": f"https://youtu.be/{yt_id}",
                    "preset": "best_mp4",
                    "download_dir": tmp,
                })
                self.assertIn("job", r_off)

    def test_smart_folder_routing_custom_rules_buckets_and_traversal_defense(self):
        with (
            tempfile.TemporaryDirectory(prefix="ytdlp_step4_route_") as tmp,
            mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "save_jobs"),
        ):
            base_dl = os.path.join(tmp, "dl")
            vid_dir = os.path.join(tmp, "Videos")
            aud_dir = os.path.join(tmp, "Music")
            rules = [
                {"domain": "youtube.com", "subdir": "YT_General"},
                {"domain": "music.youtube.com", "subdir": "YT_Music/Tracks"},
                # Simulate poisoned rules bypassed directly into SETTINGS
                {"domain": "evil1.com", "subdir": "../../outside"},
                {"domain": "evil2.com", "subdir": "/etc/passwd"},
                {"domain": "evil3.com", "subdir": r"C:\Windows"},
            ]
            with mock.patch.dict(
                ytdlp_host.SETTINGS,
                {
                    "download_dir": base_dl,
                    "use_category_dirs": False,
                    "video_dir": vid_dir,
                    "audio_dir": aud_dir,
                    "smart_folder_routing": True,
                    "folder_rules": rules,
                },
            ):
                # Longest/exact domain suffix match wins over parent domain rule listed earlier
                self.assertEqual(
                    ytdlp_host._classify_smart_subdir("https://music.youtube.com/watch?v=abc", True),
                    os.path.join("YT_Music", "Tracks"),
                )
                self.assertEqual(
                    ytdlp_host._classify_smart_subdir("https://www.youtube.com/watch?v=abc", False),
                    "YT_General",
                )

                # Traversal attempts fall back safely to capitalized domain label inside base_dir
                for bad_u in ("https://evil1.com/v.mp4", "https://evil2.com/v.mp4", "https://evil3.com/v.mp4"):
                    resolved = ytdlp_host._resolve_target_dir(is_audio=False, source_url=bad_u)
                    self.assertTrue(ytdlp_host._is_within_dir(resolved, base_dl), resolved)

                # Built-in buckets (without custom youtube.com override)
                with mock.patch.dict(ytdlp_host.SETTINGS, {"folder_rules": []}):
                    for u, expected_sub in (
                        ("https://www.youtube.com/watch?v=jNQXAC9IVRw", "YouTube"),
                        ("https://www.youtube.com/shorts/jNQXAC9IVRw", "YouTube Shorts"),
                        ("https://www.tiktok.com/@a/video/1", "TikTok"),
                        ("https://fb.watch/abc/", "Facebook"),
                        ("https://www.instagram.com/reel/abc/", "Instagram"),
                        ("https://x.com/user/status/1", "X-Twitter"),
                        ("https://www.twitch.tv/videos/1", "Twitch"),
                        ("https://www.bilibili.com/video/BV1xx", "Bilibili"),
                        ("https://vimeo.com/12345", "Vimeo"),
                        ("https://soundcloud.com/artist/track", "SoundCloud"),
                        ("https://media.archive.org/item", "Archive"),
                    ):
                        self.assertEqual(ytdlp_host._classify_smart_subdir(u, False), expected_sub, u)

                    # Category dirs + smart routing + explicit override
                    r_yt = ytdlp_host._resolve_target_dir(is_audio=False, source_url="https://www.youtube.com/shorts/abc")
                    self.assertEqual(os.path.realpath(r_yt), os.path.realpath(os.path.join(base_dl, "YouTube Shorts")))

                    explicit = os.path.join(tmp, "CustomOut")
                    self.assertEqual(
                        os.path.realpath(ytdlp_host._resolve_target_dir(is_audio=False, explicit_dir=explicit, source_url="https://tiktok.com/@x/video/1")),
                        os.path.realpath(explicit),
                    )

                    with mock.patch.dict(ytdlp_host.SETTINGS, {"use_category_dirs": True}):
                        j_aud = ytdlp_host._create_queued_job({
                            "url": "https://soundcloud.com/artist/song",
                            "preset": "audio_mp3",
                        })
                        self.assertEqual(
                            os.path.realpath(j_aud["download_dir"]),
                            os.path.realpath(os.path.join(aud_dir, "SoundCloud")),
                        )
                        with mock.patch.object(ytdlp_host, "_emit_job"), mock.patch.object(ytdlp_host, "_schedule_queue"):
                            b_res = ytdlp_host.handle_start_batch({
                                "items": [
                                    {"url": "https://vimeo.com/111", "title": "V1"},
                                    {"url": "https://vimeo.com/222", "title": "V2"},
                                ],
                                "playlist_url": "https://vimeo.com/channels/staffpicks",
                                "merge_playlist": True,
                                "preset": "best_mp4",
                                "loudnorm_lufs": True,
                                "trim_silence": True,
                            })
                        mid = b_res["merge_job_id"]
                        self.assertEqual(
                            os.path.realpath(ytdlp_host.JOBS[mid]["download_dir"]),
                            os.path.realpath(os.path.join(vid_dir, "Vimeo")),
                        )
                        self.assertTrue(ytdlp_host.JOBS[mid]["params"]["loudnorm_lufs"])
                        self.assertTrue(ytdlp_host.JOBS[mid]["params"]["trim_silence"])
                        for cid in ytdlp_host.JOBS[mid]["params"]["child_job_ids"]:
                            self.assertTrue(ytdlp_host.JOBS[cid]["params"]["loudnorm_lufs"])
                            self.assertTrue(ytdlp_host.JOBS[cid]["params"]["trim_silence"])

    def test_real_ffmpeg_loudnorm_sample_rate_and_streaming_silence_trim_av_sync(self):
        tools = ytdlp_host.discover_tools()
        ffmpeg = tools.get("ffmpeg")
        ffprobe = tools.get("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg and ffprobe required for real audio postprocess tests")

        with (
            tempfile.TemporaryDirectory(prefix="ytdlp_step4_ap_") as tmp,
            mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "PAUSED_JOBS", set()),
            mock.patch.object(ytdlp_host, "CANCELLED_JOBS", set()),
            mock.patch.object(ytdlp_host, "REMOVED_JOBS", set()),
            mock.patch.object(ytdlp_host, "RUNNING_JOB_IDS", set()),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_emit_job") as m_emit,
            mock.patch.object(ytdlp_host, "_schedule_queue"),
            mock.patch.object(
                ytdlp_host,
                "discover_tools",
                return_value={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": ffmpeg, "ffprobe": ffprobe},
            ),
        ):
            # 1) 44.1 kHz M4A with cover art + loudnorm_lufs=True -> MUST stay 44100/48000 (NEVER 96000 Hz!) & keep cover pic
            cover_jpg = os.path.join(tmp, "cover.jpg")
            subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=0.1", "-frames:v", "1", cover_jpg],
                check=True,
                capture_output=True,
            )
            dir_m4a = os.path.join(tmp, "out_m4a")
            os.makedirs(dir_m4a, exist_ok=True)

            def fake_dl_m4a(_jid, j_obj, _cmd, _env):
                fp = os.path.join(j_obj["stage_dir"], "Quiet Track [m1].m4a")
                subprocess.run(
                    [
                        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1.2",
                        "-i", cover_jpg,
                        "-map", "0:a:0", "-map", "1:v:0",
                        "-af", "volume=-18dB", "-c:a", "aac", "-b:a", "128k",
                        "-c:v", "copy", "-disposition:v:0", "attached_pic",
                        "-f", "ipod", fp,
                    ],
                    check=True,
                    capture_output=True,
                )
                ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{fp}", j_obj)
                return 0, ""

            with mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_dl_m4a):
                j_ln = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "preset": "audio_m4a",
                    "download_dir": dir_m4a,
                    "conflict_policy": "skip",  # Also verifies loudnorm forces staging work_dir even under skip!
                    "loudnorm_lufs": True,
                })
                self.assertTrue(j_ln["params"]["loudnorm_lufs"])
                ytdlp_host._download_worker(j_ln["id"])

            done_ln = ytdlp_host.JOBS[j_ln["id"]]
            self.assertEqual(done_ln["status"], "completed", done_ln)
            self.assertTrue(os.path.isfile(done_ln["final_file"]))
            prb_ln = ytdlp_host._read_ffprobe(ffprobe, done_ln["final_file"])
            aud_streams = [s for s in (prb_ln.get("streams") or []) if s.get("codec_type") == "audio"]
            pic_streams = [s for s in (prb_ln.get("streams") or []) if s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic")]
            self.assertEqual(len(aud_streams), 1)
            self.assertIn(int(aud_streams[0]["sample_rate"]), (44100, 48000))
            self.assertEqual(len(pic_streams), 1)
            emitted_ln_codes = {c.args[0].get("status_code") for c in m_emit.call_args_list}
            self.assertTrue({"audio_loudnorm", "audio_loudnorm_open"} & emitted_ln_codes, emitted_ln_codes)

            # 2) Streaming silencedetect A/V trim + loudnorm on 5.0s MP4 (1.5s red+silence, 2.0s green+440Hz, 1.5s blue+silence)
            m_emit.reset_mock()
            dir_av = os.path.join(tmp, "out_av")
            os.makedirs(dir_av, exist_ok=True)

            def fake_dl_av(_jid, j_obj, _cmd, _env):
                fp = os.path.join(j_obj["stage_dir"], "Sync Trim [v1].mp4")
                subprocess.run(
                    [
                        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=red:s=160x90:r=24:d=1.5",
                        "-f", "lavfi", "-i", "color=c=green:s=160x90:r=24:d=2.0",
                        "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=24:d=1.5",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.5",
                        "-f", "lavfi", "-i", "sine=f=440:r=48000:d=2.0",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.5",
                        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[vout];[3:a][4:a][5:a]concat=n=3:v=0:a=1[aout]",
                        "-map", "[vout]", "-map", "[aout]",
                        "-c:v", "libx264", "-g", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", fp,
                    ],
                    check=True,
                    capture_output=True,
                )
                ytdlp_host.parse_progress_line(f"{ytdlp_host.FINAL_FILE_MARKER}{fp}", j_obj)
                return 0, ""

            with mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_dl_av):
                j_av = ytdlp_host._create_queued_job({
                    "url": TEST_YT_URL,
                    "preset": "best_mp4",
                    "download_dir": dir_av,
                    "loudnorm_lufs": True,
                    "trim_silence": True,
                })
                ytdlp_host._download_worker(j_av["id"])

            done_av = ytdlp_host.JOBS[j_av["id"]]
            self.assertEqual(done_av["status"], "completed", done_av)
            out_av = done_av["final_file"]
            prb_av = ytdlp_host._read_ffprobe(ffprobe, out_av)
            dur_av = float((prb_av.get("format") or {}).get("duration") or 0.0)
            self.assertGreater(dur_av, 2.0)
            self.assertLess(dur_av, 3.6)  # Trimmed down from 5.0s
            av_aud = [s for s in (prb_av.get("streams") or []) if s.get("codec_type") == "audio"]
            self.assertIn(int(av_aud[0]["sample_rate"]), (44100, 48000))

            # Verify video green transition & audio sine onset remain synchronized (< 0.2s apart)
            sd_out = subprocess.run(
                [ffmpeg, "-nostdin", "-hide_banner", "-vn", "-i", out_av, "-af", "silencedetect=noise=-48dB:d=0.05", "-f", "null", "-"],
                capture_output=True,
                text=True,
            )
            end_matches = ytdlp_host.SILENCE_END_RE.findall(sd_out.stderr)
            self.assertTrue(end_matches, sd_out.stderr)
            audio_onset = float(end_matches[0])

            vf_json = subprocess.check_output(
                [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_frames", "-show_entries", "frame=pts_time", "-of", "json", out_av]
            )
            frames = json.loads(vf_json)["frames"]
            rgb = subprocess.check_output(
                [ffmpeg, "-v", "error", "-i", out_av, "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
            )
            frame_bytes = 160 * 90 * 3
            green_pts = None
            for idx in range(min(len(frames), len(rgb) // frame_bytes)):
                r, g, _b = rgb[idx * frame_bytes], rgb[idx * frame_bytes + 1], rgb[idx * frame_bytes + 2]
                if g > 100 and r < 50:
                    green_pts = float(frames[idx]["pts_time"])
                    break
            self.assertIsNotNone(green_pts)
            self.assertLess(abs(green_pts - audio_onset), 0.20, f"green={green_pts}, audio_onset={audio_onset}")

            emitted_av_codes = {c.args[0].get("status_code") for c in m_emit.call_args_list}
            self.assertTrue({"audio_postprocess", "audio_postprocess_open"} & emitted_av_codes, emitted_av_codes)

            # 3) Guard: all-silent audio is skipped (< 0.30s remaining guard), and clip_gif skips audio postprocess
            all_sil = os.path.join(tmp, "all_silent.m4a")
            subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.2", "-c:a", "aac", "-f", "ipod", all_sil],
                check=True,
                capture_output=True,
            )
            ytdlp_host.JOBS["sil_guard"] = {"id": "sil_guard", "status": "running"}
            ytdlp_host.WORKER_TOKENS["sil_guard"] = "tok_sg"
            sg_st, sg_out = ytdlp_host._apply_audio_postprocess(
                all_sil, "sil_guard", "tok_sg", ffmpeg, loudnorm_lufs=False, trim_silence=True
            )
            self.assertEqual(sg_st, "skipped")
            self.assertGreater(os.path.getsize(sg_out), 0)

            gif_file = os.path.join(tmp, "loop.gif")
            with open(gif_file, "wb") as gf:
                gf.write(b"GIF89a")
            gif_st, _ = ytdlp_host._apply_audio_postprocess(
                gif_file, "sil_guard", "tok_sg", ffmpeg, loudnorm_lufs=True, trim_silence=True
            )
            self.assertEqual(gif_st, "skipped")

            # 4) Trim-only (loudnorm_lufs=False, trim_silence=True) on MP3 emits audio_trim_silence & shrinks duration
            m_emit.reset_mock()
            trim_mp3 = os.path.join(tmp, "trim_only.mp3")
            subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=1.2",
                    "-f", "lavfi", "-i", "sine=f=440:r=44100:d=1.2",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=1.2",
                    "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[aout]",
                    "-map", "[aout]", "-c:a", "libmp3lame", "-q:a", "4", trim_mp3,
                ],
                check=True,
                capture_output=True,
            )
            to_st, to_out = ytdlp_host._apply_audio_postprocess(
                trim_mp3, "sil_guard", "tok_sg", ffmpeg, loudnorm_lufs=False, trim_silence=True
            )
            self.assertEqual(to_st, "ok")
            prb_to = ytdlp_host._read_ffprobe(ffprobe, to_out)
            dur_to = float((prb_to.get("format") or {}).get("duration") or 0.0)
            self.assertGreater(dur_to, 1.2)
            self.assertLess(dur_to, 2.0)
            emitted_to_codes = {c.args[0].get("status_code") for c in m_emit.call_args_list}
            self.assertTrue({"audio_trim_silence", "audio_trim_silence_open"} & emitted_to_codes, emitted_to_codes)

            # 5) Pause flag aborts silencedetect cleanly
            with ytdlp_host.STATE_LOCK:
                ytdlp_host.PAUSED_JOBS.add("sil_guard")
            p_st, _ = ytdlp_host._apply_audio_postprocess(
                trim_mp3, "sil_guard", "tok_sg", ffmpeg, loudnorm_lufs=False, trim_silence=True
            )
            self.assertEqual(p_st, "paused")
            with ytdlp_host.STATE_LOCK:
                ytdlp_host.PAUSED_JOBS.discard("sil_guard")

    def test_live_recording_args_progress_graceful_stop_mpegts_remux_and_part_salvage(self):
        tools = ytdlp_host.discover_tools()
        ffmpeg = tools.get("ffmpeg")
        ffprobe = tools.get("ffprobe")

        # 1) _build_download_args includes ffmpeg:-stats, before_dl live marker, --live-from-start, and preserves aria2c arg
        cmd = ytdlp_host._build_download_args(
            tools={"yt_dlp": "yt-dlp", "aria2c": "aria2c", "ffmpeg": ffmpeg or "ffmpeg"},
            url="https://www.youtube.com/watch?v=live1234567",
            preset="best_mp4",
            format_id=None,
            merge_audio=True,
            download_dir="/tmp/dl",
            use_aria2c=True,
            embed_subs=False,
            live_from_start=True,
        )
        self.assertIn("--live-from-start", cmd)
        dl_args_vals = [cmd[i + 1] for i, tok in enumerate(cmd[:-1]) if tok == "--downloader-args"]
        self.assertTrue(any(v.startswith("aria2c:") for v in dl_args_vals), dl_args_vals)
        self.assertIn("ffmpeg:-stats", dl_args_vals)
        print_vals = [cmd[i + 1] for i, tok in enumerate(cmd[:-1]) if tok == "--print"]
        self.assertIn("before_dl:ANTIGRAVITY_IS_LIVE:%(is_live)s", print_vals)

        # 2) _popen_kwargs win32 console support when allow_ctrl_c=True
        with mock.patch.object(ytdlp_host.sys, "platform", "win32"):
            kw_default = ytdlp_host._popen_kwargs()
            self.assertEqual(kw_default["creationflags"], ytdlp_host.CREATE_NO_WINDOW)
            fake_si = mock.Mock(dwFlags=0, wShowWindow=99)
            with mock.patch.object(ytdlp_host.subprocess, "STARTUPINFO", create=True, return_value=fake_si):
                kw_live = ytdlp_host._popen_kwargs(allow_ctrl_c=True)
                self.assertEqual(kw_live["creationflags"], getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010))
                self.assertIs(kw_live["startupinfo"], fake_si)
                self.assertEqual(fake_si.wShowWindow, getattr(subprocess, "SW_HIDE", 0))

        # 3) parse_progress_line live detection + elapsed/size ticks + stopping_live guard
        live_job = {"id": "live_p1", "status": "running", "stage": "starting", "progress": 0.0}
        self.assertTrue(ytdlp_host.parse_progress_line("ANTIGRAVITY_IS_LIVE:True", live_job))
        self.assertTrue(live_job["is_live"])
        self.assertEqual(live_job["stage"], "recording_live")
        self.assertEqual(live_job["status_code"], "recording_live")

        self.assertTrue(
            ytdlp_host.parse_progress_line(
                "frame=  240 fps=30 q=28.0 size=   4096KiB time=00:01:12.40 bitrate= 463.2kbits/s speed=1.0x",
                live_job,
            )
        )
        self.assertEqual(live_job["stage"], "recording_live")
        self.assertEqual(live_job["status_code"], "recording_live_time")
        self.assertEqual(live_job["status_args"], {"cur": "01:12", "size": "4096KiB"})

        hls_job = {"id": "live_hls", "status": "running", "stage": "extracting", "progress": 0.0}
        self.assertTrue(ytdlp_host.parse_progress_line("[hlsnative] Checking m3u8 live status", hls_job))
        self.assertTrue(hls_job["is_live"])
        self.assertEqual(hls_job["status_code"], "recording_live")

        # 4) handle_stop_live_download + _run_ytdlp_attempt keeps reading stdout on SIGINT and finishes rc==0
        with (
            tempfile.TemporaryDirectory(prefix="ytdlp_step4_live_") as tmp,
            mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
            mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
            mock.patch.object(ytdlp_host, "LIVE_STOPPING_JOBS", set()),
            mock.patch.object(ytdlp_host, "PAUSED_JOBS", set()),
            mock.patch.object(ytdlp_host, "CANCELLED_JOBS", set()),
            mock.patch.object(ytdlp_host, "REMOVED_JOBS", set()),
            mock.patch.object(ytdlp_host, "RUNNING_JOB_IDS", set()),
            mock.patch.object(ytdlp_host, "ACTIVE_PROCS", {}),
            mock.patch.object(ytdlp_host, "save_jobs"),
            mock.patch.object(ytdlp_host, "log"),
            mock.patch.object(ytdlp_host, "_emit_job"),
            mock.patch.object(ytdlp_host, "_schedule_queue"),
        ):
            fake_out_mp4 = os.path.join(tmp, "stream_out.mp4")
            script_path = os.path.join(tmp, "fake_live_ytdlp.py")
            with open(script_path, "w", encoding="utf-8") as sf:
                sf.write(
                    "import signal, sys, time\n"
                    "stopping = False\n"
                    "def on_int(_s, _f):\n"
                    "    global stopping\n"
                    "    stopping = True\n"
                    "signal.signal(signal.SIGINT, on_int)\n"
                    "print('ANTIGRAVITY_IS_LIVE:True', flush=True)\n"
                    "print('frame=10 fps=30 size=512KiB time=00:00:05.00 bitrate=800kbits/s speed=1.0x', flush=True)\n"
                    "deadline = time.time() + 8.0\n"
                    "while not stopping and time.time() < deadline:\n"
                    "    time.sleep(0.05)\n"
                    "print('[FixupMpegts] Fixing MPEG-TS in MP4 container', flush=True)\n"
                    "with open(sys.argv[1], 'wb') as outf:\n"
                    "    outf.write(b'fake-mp4')\n"
                    "print('ANTIGRAVITY_FINAL_FILE:' + sys.argv[1], flush=True)\n"
                )
            j_sig = {
                "id": "live_sig1",
                "status": "running",
                "stage": "starting",
                "progress": 0.0,
                "url": "https://example.com/live",
                "params": {},
            }
            ytdlp_host.JOBS["live_sig1"] = j_sig
            ytdlp_host.RUNNING_JOB_IDS.add("live_sig1")

            def stop_when_ready():
                deadline = time.time() + 5.0
                while time.time() < deadline:
                    with ytdlp_host.STATE_LOCK:
                        has_proc = "live_sig1" in ytdlp_host.ACTIVE_PROCS
                        is_live = bool(j_sig.get("is_live"))
                    if has_proc and is_live:
                        res = ytdlp_host.handle_request({"action": "stop_live_download", "job_id": "live_sig1"})
                        self.assertTrue(res["stopping"])
                        self.assertEqual(j_sig["status_code"], "stopping_live")
                        # Double click does not send a second SIGINT
                        with mock.patch.object(ytdlp_host, "_graceful_stop_live_proc") as m_grace:
                            ytdlp_host.handle_stop_live_download("live_sig1")
                            m_grace.assert_not_called()
                        return
                    time.sleep(0.02)

            stopper = ytdlp_host.threading.Thread(target=stop_when_ready, daemon=True)
            stopper.start()
            rc_sig, _tail = ytdlp_host._run_ytdlp_attempt(
                "live_sig1", j_sig, [sys.executable, script_path, fake_out_mp4], os.environ.copy()
            )
            stopper.join(timeout=5)
            self.assertEqual(rc_sig, 0)
            self.assertEqual(j_sig["final_file"], fake_out_mp4)
            self.assertTrue(os.path.isfile(fake_out_mp4))

            # 5) Real FFmpeg: mpegts .mp4 -> ISO MP4 remux AND .part live salvage in _download_worker
            if ffmpeg and ffprobe:
                ts_as_mp4 = os.path.join(tmp, "raw_mpegts.mp4")
                subprocess.run(
                    [
                        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "testsrc=size=160x90:rate=24:duration=1.2",
                        "-f", "lavfi", "-i", "sine=f=440:r=48000:duration=1.2",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        "-f", "mpegts", ts_as_mp4,
                    ],
                    check=True,
                    capture_output=True,
                )
                insp_ts = ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, ts_as_mp4)
                self.assertTrue(insp_ts["is_mpegts_container"])
                self.assertTrue(insp_ts["needs_remux_mp4"])
                self.assertTrue(insp_ts["needs_transcode"])
                self.assertFalse(insp_ts["needs_video"])
                self.assertFalse(insp_ts["needs_audio"])

                ytdlp_host.JOBS["remux1"] = {"id": "remux1", "status": "running"}
                ytdlp_host.WORKER_TOKENS["remux1"] = "tok_rmx"
                st_rmx, out_rmx = ytdlp_host._convert_mp4_quicktime_compat(ts_as_mp4, "remux1", "tok_rmx", ffmpeg)
                self.assertEqual(st_rmx, "ok")
                prb_iso = ytdlp_host._read_ffprobe(ffprobe, out_rmx)
                self.assertIn("mp4", str((prb_iso.get("format") or {}).get("format_name") or "").split(","))
                self.assertFalse(ytdlp_host._inspect_quicktime_mp4_compat(ffprobe, out_rmx)["is_mpegts_container"])

                # Worker .part salvage when live_stopping and yt-dlp exits rc != 0
                salv_dir = os.path.join(tmp, "out_salvage")
                os.makedirs(salv_dir, exist_ok=True)

                def fake_abrupt_live(jid, j_obj, _cmd, _env):
                    part_fp = os.path.join(j_obj["stage_dir"], "Broadcast [live99].mp4.part")
                    subprocess.run(
                        [
                            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                            "-f", "lavfi", "-i", "testsrc=size=160x90:rate=24:duration=1.5",
                            "-f", "lavfi", "-i", "sine=f=440:r=48000:duration=1.5",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                            "-f", "mpegts", part_fp,
                        ],
                        check=True,
                        capture_output=True,
                    )
                    with ytdlp_host.STATE_LOCK:
                        j_obj["is_live"] = True
                        ytdlp_host.LIVE_STOPPING_JOBS.add(jid)
                    return 130, "ERROR: Interrupted by user"

                with (
                    mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "aria2c": "aria2c", "ffmpeg": ffmpeg, "ffprobe": ffprobe}),
                    mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_abrupt_live) as m_attempt,
                ):
                    j_salv = ytdlp_host._create_queued_job({
                        "url": "https://www.twitch.tv/streamer",
                        "preset": "best_mp4",
                        "download_dir": salv_dir,
                    })
                    ytdlp_host._download_worker(j_salv["id"])

                # Must NOT retry aria2c fallback when stopping live!
                self.assertEqual(m_attempt.call_count, 1)
                done_salv = ytdlp_host.JOBS[j_salv["id"]]
                self.assertEqual(done_salv["status"], "completed", done_salv)
                self.assertEqual(done_salv["filename"], "Broadcast [live99].mp4")
                self.assertTrue(os.path.isfile(done_salv["final_file"]))
                self.assertNotIn(j_salv["id"], ytdlp_host.LIVE_STOPPING_JOBS)
                prb_salv = ytdlp_host._read_ffprobe(ffprobe, done_salv["final_file"])
                self.assertIn("mp4", str((prb_salv.get("format") or {}).get("format_name") or "").split(","))


class Step5WhisperSubtitleTests(unittest.TestCase):
    def setUp(self):
        ytdlp_host.clear_whisper_backend_cache()

    def tearDown(self):
        ytdlp_host.clear_whisper_backend_cache()

    def test_discover_whisper_backend_priority_and_install_cmd(self):
        with tempfile.TemporaryDirectory(prefix="ytdlp_step5_disc_") as tmp:
            fake_ggml = os.path.join(tmp, "ggml-small.bin")
            with open(fake_ggml, "wb") as gf:
                gf.write(b"GGML" * 32)
            empty_ggml = os.path.join(tmp, "ggml-empty.bin")
            with open(empty_ggml, "wb") as ef:
                pass

            # 1) macOS arm64 priority: mlx_whisper > faster_whisper > openai_whisper > whisper_cpp
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "darwin"),
                mock.patch.object(ytdlp_host.platform, "machine", return_value="arm64"),
                mock.patch.object(ytdlp_host, "_iter_whisper_pythons", return_value=["/fake/py"]),
                mock.patch.object(ytdlp_host, "_find_exe", side_effect=lambda cands, **kw: "/opt/bin/uv" if "uv" in cands else None),
                mock.patch.object(ytdlp_host, "_probe_python_module", side_effect=lambda py, mod: mod in ("mlx_whisper", "faster_whisper", "whisper")),
            ):
                res = ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertTrue(res["available"])
                self.assertEqual(res["backend"], "mlx_whisper")
                self.assertEqual(res["python_exe"], "/fake/py")
                self.assertEqual(res["install_cmd"], "uv tool install --python 3.12 mlx-whisper")

            # 2) macOS arm64 without uv + mlx absent -> faster_whisper wins over openai_whisper
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "darwin"),
                mock.patch.object(ytdlp_host.platform, "machine", return_value="arm64"),
                mock.patch.object(ytdlp_host, "_iter_whisper_pythons", return_value=["/fake/py"]),
                mock.patch.object(ytdlp_host, "_find_exe", return_value=None),
                mock.patch.object(ytdlp_host, "_probe_python_module", side_effect=lambda py, mod: mod in ("faster_whisper", "whisper")),
            ):
                res2 = ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertTrue(res2["available"])
                self.assertEqual(res2["backend"], "faster_whisper")
                self.assertEqual(res2["install_cmd"], "pip3 install --user mlx-whisper")

            # 3) Linux ignores mlx_whisper and picks faster_whisper, then openai_whisper
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch.object(ytdlp_host.platform, "machine", return_value="x86_64"),
                mock.patch.object(ytdlp_host, "_iter_whisper_pythons", return_value=["/fake/py"]),
                mock.patch.object(ytdlp_host, "_find_exe", side_effect=lambda cands, **kw: "/usr/bin/uv" if "uv" in cands else None),
                mock.patch.object(ytdlp_host, "_probe_python_module", side_effect=lambda py, mod: mod in ("mlx_whisper", "faster_whisper")),
            ):
                res_lin = ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertEqual(res_lin["backend"], "faster_whisper")
                self.assertEqual(res_lin["install_cmd"], "uv tool install --python 3.12 faster-whisper")

            # 4) openai_whisper CLI requires --output_format in --help
            fake_cli_proc_ok = mock.MagicMock(returncode=0, stdout="usage: whisper --output_format srt", stderr="")
            fake_cli_proc_bad = mock.MagicMock(returncode=0, stdout="Graphite whisper database tool", stderr="")

            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch.object(ytdlp_host, "_iter_whisper_pythons", return_value=[]),
                mock.patch.object(ytdlp_host, "_find_exe", side_effect=lambda cands, **kw: "/usr/local/bin/whisper" if "whisper" in cands else None),
                mock.patch.object(ytdlp_host.subprocess, "run", return_value=fake_cli_proc_ok),
            ):
                res_oai = ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertTrue(res_oai["available"])
                self.assertEqual(res_oai["backend"], "openai_whisper")
                self.assertEqual(res_oai["cli_exe"], "/usr/local/bin/whisper")

            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch.object(ytdlp_host, "_iter_whisper_pythons", return_value=[]),
                mock.patch.object(ytdlp_host, "_find_exe", side_effect=lambda cands, **kw: "/usr/local/bin/whisper" if "whisper" in cands else None),
                mock.patch.object(ytdlp_host.subprocess, "run", return_value=fake_cli_proc_bad),
            ):
                res_bad_cli = ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertFalse(res_bad_cli["available"])
                self.assertIsNone(res_bad_cli["backend"])

            # 5) whisper_cpp requires both CLI and non-empty ggml-*.bin model
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch.object(ytdlp_host, "_iter_whisper_pythons", return_value=[]),
                mock.patch.object(ytdlp_host, "_find_exe", side_effect=lambda cands, **kw: "/opt/bin/whisper-cli" if "whisper-cli" in cands else None),
                mock.patch.dict(os.environ, {"WHISPER_CPP_MODEL": fake_ggml}),
            ):
                res_cpp = ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertTrue(res_cpp["available"])
                self.assertEqual(res_cpp["backend"], "whisper_cpp")
                self.assertEqual(res_cpp["model_path"], os.path.abspath(fake_ggml))

            with (
                mock.patch.object(ytdlp_host.sys, "platform", "linux"),
                mock.patch.object(ytdlp_host, "_iter_whisper_pythons", return_value=[]),
                mock.patch.object(ytdlp_host, "_find_exe", side_effect=lambda cands, **kw: "/opt/bin/whisper-cli" if "whisper-cli" in cands else None),
                mock.patch.dict(os.environ, {"WHISPER_CPP_MODEL": empty_ggml}),
                mock.patch.object(ytdlp_host.os.path, "expanduser", side_effect=lambda p: os.path.join(tmp, "nope") if "whisper" in p else p),
                mock.patch.object(ytdlp_host.os.path, "isdir", return_value=False),
            ):
                res_cpp_empty = ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertFalse(res_cpp_empty["available"])

            # 6) Windows install_cmd with & without uv
            with (
                mock.patch.object(ytdlp_host.sys, "platform", "win32"),
                mock.patch.object(ytdlp_host, "_iter_whisper_pythons", return_value=[]),
                mock.patch.object(ytdlp_host, "_find_exe", return_value=None),
            ):
                res_win_no_uv = ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertFalse(res_win_no_uv["available"])
                self.assertEqual(res_win_no_uv["install_cmd"], "pip install --user faster-whisper")

            with (
                mock.patch.object(ytdlp_host.sys, "platform", "win32"),
                mock.patch.object(ytdlp_host, "_iter_whisper_pythons", return_value=[]),
                mock.patch.object(ytdlp_host, "_find_exe", side_effect=lambda cands, **kw: r"C:\uv\uv.exe" if "uv" in cands else None),
            ):
                res_win_uv = ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertEqual(res_win_uv["install_cmd"], "uv tool install --python 3.12 faster-whisper")

            # 7) 30s TTL cache avoids re-probing until cache expires or force_refresh=True
            with (
                mock.patch.object(ytdlp_host, "_iter_whisper_pythons", return_value=["/fake/py"]) as m_py,
                mock.patch.object(ytdlp_host, "_find_exe", return_value=None),
                mock.patch.object(ytdlp_host, "_probe_python_module", side_effect=lambda py, mod: mod == "faster_whisper"),
            ):
                ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertEqual(m_py.call_count, 1)
                ytdlp_host.discover_whisper_backend(force_refresh=False)
                self.assertEqual(m_py.call_count, 1)
                ytdlp_host.discover_whisper_backend(force_refresh=True)
                self.assertEqual(m_py.call_count, 2)

            # 8) get_tool_status exposes whisper fields
            with mock.patch.object(
                ytdlp_host,
                "discover_whisper_backend",
                return_value={"available": True, "backend": "mlx_whisper", "install_cmd": "uv tool install --python 3.12 mlx-whisper"},
            ):
                status = ytdlp_host.get_tool_status()
                self.assertTrue(status["whisper"])
                self.assertEqual(status["whisper_backend"], "mlx_whisper")
                self.assertEqual(status["whisper_install_cmd"], "uv tool install --python 3.12 mlx-whisper")

    def test_whisper_settings_validation_and_persistence(self):
        saved_cfg_backup = None
        if os.path.exists(ytdlp_host.CONFIG_PATH):
            with open(ytdlp_host.CONFIG_PATH, "rb") as f:
                saved_cfg_backup = f.read()
        orig_settings = copy.deepcopy(ytdlp_host.SETTINGS)
        try:
            self.assertIn("ai_subtitles", ytdlp_host.VALID_PRESETS)
            self.assertFalse(ytdlp_host.DEFAULT_SETTINGS["auto_ai_subs"])
            self.assertEqual(ytdlp_host.DEFAULT_SETTINGS["whisper_model"], "small")
            self.assertEqual(ytdlp_host.DEFAULT_SETTINGS["whisper_lang"], "auto")

            with mock.patch.object(ytdlp_host, "_schedule_queue"):
                resp = ytdlp_host.handle_request({
                    "action": "update_settings",
                    "settings": {
                        "auto_ai_subs": True,
                        "whisper_model": "large-v3-turbo",
                        "whisper_lang": "FR",
                    },
                })
            self.assertTrue(resp["settings"]["auto_ai_subs"])
            self.assertEqual(resp["settings"]["whisper_model"], "large-v3-turbo")
            self.assertEqual(resp["settings"]["whisper_lang"], "fr")

            # Empty whisper_lang normalizes cleanly to "auto"
            with mock.patch.object(ytdlp_host, "_schedule_queue"):
                resp2 = ytdlp_host.handle_request({
                    "action": "update_settings",
                    "settings": {"whisper_lang": ""},
                })
            self.assertEqual(resp2["settings"]["whisper_lang"], "auto")

            # Invalid model / garbage lang rejected cleanly without mutating settings
            with self.assertRaises(ValueError):
                ytdlp_host._apply_settings_dict({"whisper_model": "nonexistent-model"})
            with self.assertRaises(ValueError):
                ytdlp_host._apply_settings_dict({"whisper_lang": "english_garbage!"})
            self.assertEqual(ytdlp_host.SETTINGS["whisper_model"], "large-v3-turbo")
            self.assertEqual(ytdlp_host.SETTINGS["whisper_lang"], "auto")

            # Reload from CONFIG_PATH preserves Whisper settings
            with mock.patch.object(ytdlp_host, "_apply_settings_dict", wraps=ytdlp_host._apply_settings_dict):
                ytdlp_host.SETTINGS["auto_ai_subs"] = False
                ytdlp_host.SETTINGS["whisper_model"] = "tiny"
                ytdlp_host.load_state()
                self.assertTrue(ytdlp_host.SETTINGS["auto_ai_subs"])
                self.assertEqual(ytdlp_host.SETTINGS["whisper_model"], "large-v3-turbo")
                self.assertEqual(ytdlp_host.SETTINGS["whisper_lang"], "auto")
        finally:
            ytdlp_host.SETTINGS.clear()
            ytdlp_host.SETTINGS.update(orig_settings)
            if saved_cfg_backup is None:
                if os.path.exists(ytdlp_host.CONFIG_PATH):
                    os.remove(ytdlp_host.CONFIG_PATH)
            else:
                with open(ytdlp_host.CONFIG_PATH, "wb") as f:
                    f.write(saved_cfg_backup)

    def test_generate_ai_subtitles_security_and_missing_whisper(self):
        with tempfile.TemporaryDirectory(prefix="ytdlp_step5_sec_") as tmp:
            dl_dir = os.path.join(tmp, "allowed")
            outside_dir = os.path.join(tmp, "outside")
            os.makedirs(dl_dir, exist_ok=True)
            os.makedirs(outside_dir, exist_ok=True)

            valid_mp4 = os.path.join(dl_dir, "sample.mp4")
            outside_mp4 = os.path.join(outside_dir, "secret.mp4")
            with open(valid_mp4, "wb") as f:
                f.write(b"mp4")
            with open(outside_mp4, "wb") as f:
                f.write(b"mp4")

            bad_files = []
            for ext in (".srt", ".vtt", ".ass", ".png", ".jpg", ".jpeg", ".webp", ".gif"):
                bf = os.path.join(dl_dir, f"bad{ext}")
                with open(bf, "wb") as f:
                    f.write(b"x")
                bad_files.append(bf)

            with (
                mock.patch.dict(ytdlp_host.SETTINGS, {"download_dir": dl_dir, "video_dir": dl_dir, "audio_dir": dl_dir, "recent_dirs": [dl_dir]}),
                mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
                mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
                mock.patch.object(ytdlp_host, "save_jobs"),
                mock.patch.object(ytdlp_host, "_emit_job"),
                mock.patch.object(ytdlp_host, "_schedule_queue"),
            ):
                # 1) Uncompleted job rejected
                ytdlp_host.JOBS["j_run"] = {"id": "j_run", "status": "running", "final_file": valid_mp4, "download_dir": dl_dir}
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_generate_ai_subtitles({"job_id": "j_run"})

                # 2) Path outside _is_path_allowed rejected
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_generate_ai_subtitles({"path": outside_mp4})
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_generate_ai_subtitles({"path": os.path.join(dl_dir, "..", "outside", "secret.mp4")})

                # 3) Non-media / subtitle / image extensions rejected
                for bf in bad_files:
                    with self.assertRaises(ValueError):
                        ytdlp_host.handle_generate_ai_subtitles({"path": bf})

                # 4) Missing Whisper returns structured missing_whisper + install_cmd
                with mock.patch.object(
                    ytdlp_host,
                    "discover_whisper_backend",
                    return_value={
                        "available": False,
                        "backend": None,
                        "python_exe": None,
                        "cli_exe": None,
                        "model_path": None,
                        "install_cmd": "pip3 install --user mlx-whisper",
                    },
                ):
                    res_miss = ytdlp_host.handle_request({"action": "generate_ai_subtitles", "path": valid_mp4})
                self.assertTrue(res_miss["missing_whisper"])
                self.assertEqual(res_miss["whisper_install_cmd"], "pip3 install --user mlx-whisper")
                self.assertEqual(len(ytdlp_host.JOB_QUEUE), 0)

    def test_generate_ai_subtitles_runner_progress_cancel_and_embed(self):
        ffmpeg = ytdlp_host._find_exe(["ffmpeg"])
        ffprobe = ytdlp_host._find_exe(["ffprobe"])
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe required for Step 5 Whisper runner & embed test")

        with tempfile.TemporaryDirectory(prefix="ytdlp_step5_run_") as tmp:
            dl_dir = os.path.join(tmp, "downloads")
            fake_pkg_dir = os.path.join(tmp, "fake_site")
            os.makedirs(dl_dir, exist_ok=True)
            os.makedirs(fake_pkg_dir, exist_ok=True)

            src_mp4 = os.path.join(dl_dir, "demo_talk.mp4")
            subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=size=160x90:rate=24:duration=2.0",
                    "-f", "lavfi", "-i", "sine=f=440:r=48000:duration=2.0",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    src_mp4,
                ],
                check=True,
                capture_output=True,
            )

            # Fake faster_whisper module executed by real _FASTER_WHISPER_RUNNER_SCRIPT
            with open(os.path.join(fake_pkg_dir, "faster_whisper.py"), "w", encoding="utf-8") as fwf:
                fwf.write(
                    "import os, time\n"
                    "class _Seg:\n"
                    "    def __init__(self, start, end, text):\n"
                    "        self.start = start\n"
                    "        self.end = end\n"
                    "        self.text = text\n"
                    "class WhisperModel:\n"
                    "    def __init__(self, model_name, device='auto', compute_type='default'):\n"
                    "        self.model_name = model_name\n"
                    "    def transcribe(self, wav_path, **kw):\n"
                    "        if os.environ.get('FAKE_WHISPER_SLEEP') == '1':\n"
                    "            time.sleep(10)\n"
                    "        segs = [\n"
                    "            _Seg(0.0, 1.0, 'Xin chào thế giới'),\n"
                    "            _Seg(1.0, 2.0, 'Phụ đề AI ngoại tuyến'),\n"
                    "        ]\n"
                    "        return iter(segs), None\n"
                )

            w_info = {
                "available": True,
                "backend": "faster_whisper",
                "python_exe": sys.executable,
                "cli_exe": None,
                "model_path": None,
                "install_cmd": "pip3 install --user faster-whisper",
            }
            orig_pp = os.environ.get("PYTHONPATH")
            new_pp = fake_pkg_dir if not orig_pp else f"{fake_pkg_dir}{os.pathsep}{orig_pp}"

            with (
                mock.patch.dict(os.environ, {"PYTHONPATH": new_pp}),
                mock.patch.dict(ytdlp_host.SETTINGS, {"download_dir": dl_dir, "video_dir": dl_dir, "audio_dir": dl_dir, "recent_dirs": [dl_dir]}),
                mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
                mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
                mock.patch.object(ytdlp_host, "RUNNING_JOB_IDS", set()),
                mock.patch.object(ytdlp_host, "WORKER_TOKENS", {}),
                mock.patch.object(ytdlp_host, "ACTIVE_PROCS", {}),
                mock.patch.object(ytdlp_host, "CANCELLED_JOBS", set()),
                mock.patch.object(ytdlp_host, "PAUSED_JOBS", set()),
                mock.patch.object(ytdlp_host, "REMOVED_JOBS", set()),
                mock.patch.object(ytdlp_host, "save_jobs"),
                mock.patch.object(ytdlp_host, "log"),
                mock.patch.object(ytdlp_host, "discover_whisper_backend", return_value=w_info),
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": None, "aria2c": None, "ffmpeg": ffmpeg, "ffprobe": ffprobe, "deno": None, "node": None, "idm": None}),
                mock.patch.object(ytdlp_host, "_emit_job") as m_emit,
                mock.patch.object(ytdlp_host, "_schedule_queue") as m_sched,
            ):
                # Completed source job + embed=True -> generates UTF-8 .srt + embeds into .mp4
                ytdlp_host.JOBS["src_ok"] = {
                    "id": "src_ok",
                    "status": "completed",
                    "url": "https://example.com/talk",
                    "final_file": src_mp4,
                    "download_dir": dl_dir,
                }
                res = ytdlp_host.handle_request({
                    "action": "generate_ai_subtitles",
                    "job_id": "src_ok",
                    "lang": "vi",
                    "model": "tiny",
                    "embed": True,
                })
                m_sched.assert_called_once()
                sub_job = res["job"]
                sub_id = sub_job["id"]
                self.assertTrue(sub_id.startswith("sub_"))
                self.assertEqual(sub_job["preset"], "ai_subtitles")

                ytdlp_host._whisper_worker(sub_id)
                done_sub = ytdlp_host.JOBS[sub_id]
                self.assertEqual(done_sub["status"], "completed", done_sub)
                self.assertEqual(done_sub["status_code"], "done")
                out_srt = done_sub["final_file"]
                self.assertTrue(out_srt and out_srt.endswith(".vi.srt") and os.path.isfile(out_srt))
                with open(out_srt, "r", encoding="utf-8") as sf:
                    srt_body = sf.read()
                self.assertIn("Xin chào thế giới", srt_body)
                self.assertIn("Phụ đề AI ngoại tuyến", srt_body)

                emitted_codes = [c.args[0].get("status_code") for c in m_emit.call_args_list]
                self.assertIn("ai_subtitles_extract", emitted_codes)
                self.assertIn("ai_subtitles_loading", emitted_codes)
                self.assertIn("ai_subtitles", emitted_codes)
                self.assertIn("done", emitted_codes)

                # Confirm ffmpeg embedded subtitle track into src_mp4
                prb = ytdlp_host._read_ffprobe(ffprobe, src_mp4)
                sub_streams = [st for st in (prb.get("streams") or []) if st.get("codec_type") == "subtitle"]
                self.assertTrue(sub_streams, f"Expected embedded subtitle stream in {src_mp4}: {prb}")

                # Cancellation test: cancel mid-transcription keeps source media safe & cleans temp wav
                with mock.patch.dict(os.environ, {"PYTHONPATH": new_pp, "FAKE_WHISPER_SLEEP": "1"}):
                    res_c = ytdlp_host.handle_generate_ai_subtitles({"path": src_mp4, "lang": "auto", "model": "tiny"})
                    c_id = res_c["job"]["id"]

                    def canceller():
                        deadline = time.time() + 5.0
                        while time.time() < deadline:
                            with ytdlp_host.STATE_LOCK:
                                proc_ready = c_id in ytdlp_host.ACTIVE_PROCS and ytdlp_host.JOBS.get(c_id, {}).get("status_code") == "ai_subtitles_loading"
                            if proc_ready:
                                ytdlp_host.handle_cancel_download(c_id)
                                return
                            time.sleep(0.02)

                    ct = ytdlp_host.threading.Thread(target=canceller, daemon=True)
                    ct.start()
                    ytdlp_host._whisper_worker(c_id)
                    ct.join(timeout=5)
                    c_job = ytdlp_host.JOBS[c_id]
                    self.assertEqual(c_job["status"], "cancelled")
                    self.assertTrue(os.path.isfile(src_mp4))
                    leftover_wavs = [fn for fn in os.listdir(dl_dir) if fn.startswith(".ytdlp_w_")]
                    self.assertEqual(leftover_wavs, [])

    def test_auto_ai_subs_with_playback_speed_ordering(self):
        ffmpeg = ytdlp_host._find_exe(["ffmpeg"])
        ffprobe = ytdlp_host._find_exe(["ffprobe"])
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe required for Step 5 auto_ai_subs + speed test")

        with tempfile.TemporaryDirectory(prefix="ytdlp_step5_auto_") as tmp:
            out_dir = os.path.join(tmp, "out")
            os.makedirs(out_dir, exist_ok=True)
            seen_calls = []

            def fake_ytdlp_download(jid, j_obj, _cmd, _env):
                staged_mp4 = os.path.join(j_obj["stage_dir"], "Lecture [lec1].mp4")
                subprocess.run(
                    [
                        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "testsrc=size=160x90:rate=24:duration=2.0",
                        "-f", "lavfi", "-i", "sine=f=440:r=48000:duration=2.0",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        staged_mp4,
                    ],
                    check=True,
                    capture_output=True,
                )
                with ytdlp_host.STATE_LOCK:
                    j_obj["final_file"] = staged_mp4
                return 0, ""

            def fake_transcribe(**kw):
                src = kw["src_media_path"]
                out_srt = kw["out_srt_path"]
                seen_calls.append((src, out_srt))
                # Must run BEFORE speed conversion on 1.0x staged media
                self.assertNotIn("[2x]", os.path.basename(src))
                with open(out_srt, "w", encoding="utf-8") as sf:
                    sf.write("1\n00:00:02,000 --> 00:00:04,000\nXin chào 1x\n")
                return "ok", out_srt

            with (
                mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
                mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
                mock.patch.object(ytdlp_host, "RUNNING_JOB_IDS", set()),
                mock.patch.object(ytdlp_host, "WORKER_TOKENS", {}),
                mock.patch.object(ytdlp_host, "ACTIVE_PROCS", {}),
                mock.patch.object(ytdlp_host, "save_jobs"),
                mock.patch.object(ytdlp_host, "log"),
                mock.patch.object(ytdlp_host, "_emit_job"),
                mock.patch.object(ytdlp_host, "_schedule_queue"),
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": ffmpeg, "ffprobe": ffprobe}),
                mock.patch.object(ytdlp_host, "discover_whisper_backend", return_value={"available": True, "backend": "faster_whisper", "python_exe": sys.executable, "cli_exe": None, "model_path": None, "install_cmd": ""}),
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_ytdlp_download),
                mock.patch.object(ytdlp_host, "_transcribe_media_to_srt", side_effect=fake_transcribe),
            ):
                job = ytdlp_host._create_queued_job({
                    "url": "https://example.com/lecture",
                    "preset": "best_mp4",
                    "download_dir": out_dir,
                    "playback_speed": 2.0,
                    "auto_ai_subs": True,
                    "save_subs_file": False,
                    "whisper_model": "small",
                    "whisper_lang": "vi",
                })
                ytdlp_host._download_worker(job["id"])

                done_job = ytdlp_host.JOBS[job["id"]]
                self.assertEqual(done_job["status"], "completed", done_job)
                self.assertEqual(len(seen_calls), 1)
                expected_mp4 = os.path.join(out_dir, "Lecture [lec1] [2x].mp4")
                expected_srt = os.path.join(out_dir, "Lecture [lec1] [2x].vi.srt")
                self.assertEqual(done_job["final_file"], expected_mp4)
                self.assertTrue(os.path.isfile(expected_mp4))
                self.assertTrue(os.path.isfile(expected_srt), f"Missing sidecar {expected_srt}: {os.listdir(out_dir)}")
                with open(expected_srt, "r", encoding="utf-8") as sf:
                    scaled_srt = sf.read()
                # Timestamps scaled by 1 / 2.0 -> 00:00:01,000 --> 00:00:02,000
                self.assertIn("00:00:01,000 --> 00:00:02,000", scaled_srt)
                self.assertIn("Xin chào 1x", scaled_srt)

            # Graceful skip when auto_ai_subs=True but Whisper is missing (download still completes)
            with (
                mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
                mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
                mock.patch.object(ytdlp_host, "RUNNING_JOB_IDS", set()),
                mock.patch.object(ytdlp_host, "WORKER_TOKENS", {}),
                mock.patch.object(ytdlp_host, "ACTIVE_PROCS", {}),
                mock.patch.object(ytdlp_host, "save_jobs"),
                mock.patch.object(ytdlp_host, "log"),
                mock.patch.object(ytdlp_host, "_emit_job"),
                mock.patch.object(ytdlp_host, "_schedule_queue"),
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": ffmpeg, "ffprobe": ffprobe}),
                mock.patch.object(ytdlp_host, "discover_whisper_backend", return_value={"available": False, "backend": None, "install_cmd": "pip3 install --user mlx-whisper"}),
                mock.patch.object(ytdlp_host, "_run_ytdlp_attempt", side_effect=fake_ytdlp_download),
            ):
                job2 = ytdlp_host._create_queued_job({
                    "url": "https://example.com/lecture2",
                    "preset": "best_mp4",
                    "download_dir": out_dir,
                    "auto_ai_subs": True,
                })
                ytdlp_host._download_worker(job2["id"])
                self.assertEqual(ytdlp_host.JOBS[job2["id"]]["status"], "completed")

    def test_step5_adversarial_regressions(self):
        ffmpeg = ytdlp_host._find_exe(["ffmpeg"])
        ffprobe = ytdlp_host._find_exe(["ffprobe"])
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe required for Step 5 adversarial regression tests")

        with tempfile.TemporaryDirectory(prefix="ytdlp_step5_adv_") as tmp:
            dl_dir = os.path.join(tmp, "dl")
            os.makedirs(dl_dir, exist_ok=True)

            # 1) _embed_srt_into_staged_video preserves pre-existing 0:s? stream AND handles empty SRT safely
            vid_multi_sub = os.path.join(dl_dir, "multi_sub.mp4")
            subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=size=160x90:rate=24:duration=1.5",
                    "-f", "lavfi", "-i", "sine=f=440:r=48000:duration=1.5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    vid_multi_sub,
                ],
                check=True,
                capture_output=True,
            )
            srt_en = os.path.join(dl_dir, "s.en.srt")
            srt_vi = os.path.join(dl_dir, "s.vi.srt")
            srt_empty = os.path.join(dl_dir, "s.empty.srt")
            with open(srt_en, "w", encoding="utf-8") as f:
                f.write("1\n00:00:00,100 --> 00:00:01,000\nHello world\n\n")
            with open(srt_vi, "w", encoding="utf-8") as f:
                f.write("1\n00:00:00,100 --> 00:00:01,000\nXin chao\n\n")
            with open(srt_empty, "w", encoding="utf-8") as f:
                pass
            self.assertFalse(ytdlp_host._embed_srt_into_staged_video(ffmpeg, vid_multi_sub, [srt_empty]))
            self.assertTrue(ytdlp_host._embed_srt_into_staged_video(ffmpeg, vid_multi_sub, [srt_en]))
            self.assertTrue(ytdlp_host._embed_srt_into_staged_video(ffmpeg, vid_multi_sub, [srt_vi]))
            prb_multi = ytdlp_host._read_ffprobe(ffprobe, vid_multi_sub)
            sub_streams = [st for st in (prb_multi.get("streams") or []) if st.get("codec_type") == "subtitle"]
            self.assertEqual(len(sub_streams), 2, f"Expected 2 preserved subtitle tracks, got: {prb_multi}")

            # 2) _finalize_staged_outputs with auto_ai_subs + embed_subs=True on audio_mp3 & 0-byte .srt does NOT crash
            stage_a = os.path.join(dl_dir, ".ytdlp_stage_audio")
            os.makedirs(stage_a, exist_ok=True)
            staged_mp3 = os.path.join(stage_a, "song.mp3")
            staged_empty_srt = os.path.join(stage_a, "song.srt")
            with open(staged_mp3, "wb") as f:
                f.write(b"ID3" + b"\x00" * 64)
            with open(staged_empty_srt, "w", encoding="utf-8") as f:
                pass
            moved_mp3 = ytdlp_host._finalize_staged_outputs(
                work_dir=stage_a,
                target_dir=dl_dir,
                policy="rename",
                split_chapters=False,
                final_cand=staged_mp3,
                cookie_file=None,
                save_subs_file=True,
                embed_subs=True,
                ffmpeg_exe=ffmpeg,
            )
            self.assertTrue(moved_mp3 and os.path.isfile(moved_mp3))

            # 3) _shift_srt_timestamps shifts & clamps cues cleanly after trim_silence
            shift_srt = os.path.join(dl_dir, "shifted.srt")
            with open(shift_srt, "w", encoding="utf-8") as f:
                f.write("1\n00:00:00,200 --> 00:00:00,800\nNoise intro\n\n2\n00:00:02,000 --> 00:00:04,000\nSpeech\n\n")
            self.assertTrue(ytdlp_host._shift_srt_timestamps(shift_srt, -1.0))
            with open(shift_srt, "r", encoding="utf-8") as f:
                shifted_txt = f.read()
            self.assertNotIn("Noise intro", shifted_txt)
            self.assertIn("00:00:01,000 --> 00:00:03,000", shifted_txt)
            self.assertIn("Speech", shifted_txt)

            # 4) openai_whisper maps large-v3-turbo -> turbo & whisper_cpp passes -l auto
            stage_w = os.path.join(dl_dir, "src_for_cli.wav")
            subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:r=16000:duration=0.5", "-ac", "1", "-ar", "16000", stage_w],
                check=True,
                capture_output=True,
            )
            vid_no_audio = os.path.join(dl_dir, "silent_vid.mp4")
            subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=128x72:rate=24:duration=0.5", "-c:v", "libx264", vid_no_audio],
                check=True,
                capture_output=True,
            )
            dummy_job = {"id": "adv1", "rev": 1, "progress": 0.0}
            st_na, msg_na = ytdlp_host._transcribe_media_to_srt(
                job=dummy_job, job_id="adv1", my_token="tok", ffmpeg_exe=ffmpeg,
                src_media_path=vid_no_audio, out_srt_path=os.path.join(dl_dir, "na.srt"),
                backend_info={"available": True, "backend": "faster_whisper", "python_exe": sys.executable},
            )
            self.assertEqual(st_na, "error")
            self.assertIn("âm thanh", msg_na.lower())

            captured_cmds = []
            orig_popen = ytdlp_host.subprocess.Popen
            def fake_popen(cmd, *args, **kwargs):
                if isinstance(cmd, list) and cmd and os.path.basename(str(cmd[0])) in ("whisper", "whisper-cli"):
                    captured_cmds.append(list(cmd))
                    p = mock.MagicMock()
                    p.poll.return_value = 0
                    p.wait.return_value = 0
                    p.stdout = mock.MagicMock()
                    p.stdout.fileno.return_value = -1
                    return p
                return orig_popen(cmd, *args, **kwargs)

            with (
                mock.patch.object(ytdlp_host, "_register_proc", return_value=None),
                mock.patch.object(ytdlp_host, "_iter_process_lines", return_value=iter([])),
                mock.patch.object(ytdlp_host.subprocess, "Popen", side_effect=fake_popen),
                mock.patch.object(ytdlp_host, "_emit_job"),
            ):
                # Expect clean "not produced" since mocked whisper doesn't write output.srt, but command args captured!
                ytdlp_host._transcribe_media_to_srt(
                    job=dummy_job, job_id="adv_oai", my_token="t1", ffmpeg_exe=ffmpeg,
                    src_media_path=stage_w, out_srt_path=os.path.join(dl_dir, "oai.srt"),
                    model_name="large-v3-turbo", lang="vi",
                    backend_info={"available": True, "backend": "openai_whisper", "cli_exe": "/fake/whisper", "python_exe": None},
                )
                ggml = os.path.join(tmp, "ggml-small.bin")
                with open(ggml, "wb") as gf:
                    gf.write(b"GGML" * 16)
                ytdlp_host._transcribe_media_to_srt(
                    job=dummy_job, job_id="adv_cpp", my_token="t2", ffmpeg_exe=ffmpeg,
                    src_media_path=stage_w, out_srt_path=os.path.join(dl_dir, "cpp.srt"),
                    model_name="small", lang="auto",
                    backend_info={"available": True, "backend": "whisper_cpp", "cli_exe": "/fake/whisper-cli", "model_path": ggml},
                )
            oai_cmd = next(c for c in captured_cmds if c[0] == "/fake/whisper")
            self.assertEqual(oai_cmd[oai_cmd.index("--model") + 1], "turbo")
            cpp_cmd = next(c for c in captured_cmds if c[0] == "/fake/whisper-cli")
            self.assertEqual(cpp_cmd[cpp_cmd.index("-l") + 1], "auto")

            # 5) Duplicate active sub_* job returns duplicate=True cleanly & symlink escape blocked
            outside_dir = os.path.join(tmp, "outside")
            os.makedirs(outside_dir, exist_ok=True)
            secret_vid = os.path.join(outside_dir, "secret.mp4")
            with open(secret_vid, "wb") as sf:
                sf.write(b"x")
            symlink_vid = os.path.join(dl_dir, "sym.mp4")
            os.symlink(secret_vid, symlink_vid)
            with (
                mock.patch.dict(ytdlp_host.SETTINGS, {"download_dir": dl_dir, "video_dir": dl_dir, "audio_dir": dl_dir, "recent_dirs": [dl_dir]}),
                mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
                mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
                mock.patch.object(ytdlp_host, "save_jobs"),
                mock.patch.object(ytdlp_host, "_emit_job"),
                mock.patch.object(ytdlp_host, "_schedule_queue"),
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": None, "aria2c": None, "ffmpeg": ffmpeg, "ffprobe": ffprobe}),
                mock.patch.object(ytdlp_host, "discover_whisper_backend", return_value={"available": True, "backend": "faster_whisper", "python_exe": sys.executable}),
            ):
                with self.assertRaises(RuntimeError):
                    ytdlp_host.handle_generate_ai_subtitles({"path": symlink_vid})
                first_res = ytdlp_host.handle_generate_ai_subtitles({"path": vid_multi_sub, "model": "small", "lang": "auto"})
                self.assertIn("job", first_res)
                dup_res = ytdlp_host.handle_generate_ai_subtitles({"path": vid_multi_sub, "model": "small", "lang": "auto"})
                self.assertTrue(dup_res.get("duplicate"))
                self.assertEqual(dup_res.get("duplicate_reason"), "active")

    def test_audit_regressions_dotfile_srt_embed_resume_live_race_and_per_file_trim(self):
        ffmpeg = ytdlp_host._find_exe(["ffmpeg"])
        ffprobe = ytdlp_host._find_exe(["ffprobe"])
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe required for audit regression tests")

        with tempfile.TemporaryDirectory(prefix="ytdlp_audit_reg_") as tmp:
            dl_dir = os.path.join(tmp, "dl")
            os.makedirs(dl_dir, exist_ok=True)

            # 1) [HIGH #1] openai_whisper CLI writing dotfile .ytdlp_w_*.srt inside tmp_out_dir succeeds
            src_wav = os.path.join(dl_dir, "dot_src.wav")
            subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:r=16000:duration=0.5", "-ac", "1", "-ar", "16000", src_wav],
                check=True,
                capture_output=True,
            )
            fake_oai_cli = os.path.join(tmp, "fake_whisper_cli.py")
            with open(fake_oai_cli, "w", encoding="utf-8") as wf:
                wf.write(
                    f"#!{sys.executable}\n"
                    "import os, sys\n"
                    "wav_in = sys.argv[1]\n"
                    "out_dir = sys.argv[sys.argv.index('--output_dir') + 1]\n"
                    "stem = os.path.splitext(os.path.basename(wav_in))[0]\n"
                    "assert stem.startswith('.ytdlp_w_'), f'expected dotfile wav stem, got {stem}'\n"
                    "out_srt = os.path.join(out_dir, stem + '.srt')\n"
                    "with open(out_srt, 'w', encoding='utf-8') as f:\n"
                    "    f.write('1\\n00:00:00,000 --> 00:00:00,450\\nDotfile Whisper OK\\n\\n')\n"
                )
            os.chmod(fake_oai_cli, 0o755)
            dot_out_srt = os.path.join(dl_dir, "dot_out.srt")
            dot_job = {"id": "dot_j1", "rev": 1, "progress": 0.0}
            with mock.patch.object(ytdlp_host, "_emit_job"):
                st_dot, msg_dot = ytdlp_host._transcribe_media_to_srt(
                    job=dot_job,
                    job_id="dot_j1",
                    my_token="tok_dot",
                    ffmpeg_exe=ffmpeg,
                    src_media_path=src_wav,
                    out_srt_path=dot_out_srt,
                    model_name="small",
                    lang="en",
                    backend_info={"available": True, "backend": "openai_whisper", "cli_exe": fake_oai_cli, "python_exe": None},
                )
            self.assertEqual(st_dot, "ok", msg_dot)
            self.assertTrue(os.path.isfile(dot_out_srt))
            with open(dot_out_srt, "r", encoding="utf-8") as rf:
                self.assertIn("Dotfile Whisper OK", rf.read())

            # 2) [HIGH #3] _embed_srt_into_staged_video with job_id + token works cleanly without piping stdout
            vid_emb = os.path.join(dl_dir, "emb_devnull.mp4")
            subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=size=160x90:rate=24:duration=0.6",
                    "-f", "lavfi", "-i", "sine=f=440:r=48000:duration=0.6",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    vid_emb,
                ],
                check=True,
                capture_output=True,
            )
            seen_popen_stdio = []
            orig_popen = ytdlp_host.subprocess.Popen

            def spy_embed_popen(*args, **kwargs):
                seen_popen_stdio.append((kwargs.get("stdout"), kwargs.get("stderr")))
                return orig_popen(*args, **kwargs)

            with (
                mock.patch.dict(ytdlp_host.JOBS, {"emb_j": {"id": "emb_j", "status": "running", "rev": 1}}, clear=False),
                mock.patch.object(ytdlp_host, "WORKER_TOKENS", {"emb_j": "tok_emb"}),
                mock.patch.object(ytdlp_host.subprocess, "Popen", side_effect=spy_embed_popen),
            ):
                emb_ok = ytdlp_host._embed_srt_into_staged_video(
                    ffmpeg,
                    vid_emb,
                    [dot_out_srt],
                    job_id="emb_j",
                    token="tok_emb",
                )
            self.assertTrue(emb_ok)
            self.assertEqual(seen_popen_stdio, [(subprocess.DEVNULL, subprocess.DEVNULL)])
            emb_probe = ytdlp_host._read_ffprobe(ffprobe, vid_emb)
            self.assertTrue(any(st.get("codec_type") == "subtitle" for st in (emb_probe.get("streams") or [])))

            # 3) [MED #4] auto_ai_subs + playback_speed resume after 1x source already consumed still preserves & scales .srt
            resume_dir = os.path.join(tmp, "resume_dl")
            os.makedirs(resume_dir, exist_ok=True)
            stage_res = os.path.join(resume_dir, ".ytdlp_stage_res1")
            os.makedirs(stage_res, exist_ok=True)
            consumed_1x_src = os.path.join(stage_res, "Lesson [ls1].mp4")  # already deleted by _speed_staged_media
            sped_2x_fp = os.path.join(stage_res, "Lesson [ls1] [2x].mp4")
            shutil.copy2(vid_emb, sped_2x_fp)
            staged_srt = os.path.join(stage_res, "Lesson [ls1].vi.srt")
            with open(staged_srt, "w", encoding="utf-8") as sf:
                sf.write("1\n00:00:02,000 --> 00:00:04,000\nResume preserved SRT\n\n")

            with (
                mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
                mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
                mock.patch.object(ytdlp_host, "RUNNING_JOB_IDS", set()),
                mock.patch.object(ytdlp_host, "WORKER_TOKENS", {}),
                mock.patch.object(ytdlp_host, "ACTIVE_PROCS", {}),
                mock.patch.object(ytdlp_host, "save_jobs"),
                mock.patch.object(ytdlp_host, "log"),
                mock.patch.object(ytdlp_host, "_emit_job"),
                mock.patch.object(ytdlp_host, "_schedule_queue"),
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "aria2c": None, "ffmpeg": ffmpeg, "ffprobe": ffprobe}),
                mock.patch.object(ytdlp_host, "discover_whisper_backend", return_value={"available": True, "backend": "faster_whisper", "python_exe": sys.executable, "cli_exe": None, "model_path": None, "install_cmd": ""}),
                mock.patch.object(ytdlp_host, "_transcribe_media_to_srt") as m_transcribe_res,
            ):
                res_job = ytdlp_host._create_queued_job({
                    "url": "https://example.com/lesson",
                    "preset": "best_mp4",
                    "download_dir": resume_dir,
                    "playback_speed": 2.0,
                    "auto_ai_subs": True,
                    "save_subs_file": False,
                    "whisper_lang": "vi",
                })
                res_job["stage_dir"] = stage_res
                res_job["speed_stage_sources"] = [consumed_1x_src]
                res_job["ai_subs_stage_done"] = [consumed_1x_src]
                ytdlp_host._download_worker(res_job["id"])

                done_res = ytdlp_host.JOBS[res_job["id"]]
                self.assertEqual(done_res["status"], "completed", done_res)
                m_transcribe_res.assert_not_called()
                out_srt_res = os.path.join(resume_dir, "Lesson [ls1] [2x].vi.srt")
                self.assertTrue(os.path.isfile(out_srt_res), f"Expected preserved sidecar {out_srt_res}: {os.listdir(resume_dir)}")
                with open(out_srt_res, "r", encoding="utf-8") as rf:
                    txt_res = rf.read()
                self.assertIn("00:00:01,000 --> 00:00:02,000", txt_res)
                self.assertIn("Resume preserved SRT", txt_res)

            # 4) [MED #6] handle_stop_live_download before ACTIVE_PROCS registration signals proc when _run_ytdlp_attempt starts
            live_jid = "live_race_1"
            live_job = {
                "id": live_jid,
                "status": "running",
                "stage": "downloading",
                "is_live": True,
                "rev": 1,
                "url": "https://example.com/live",
            }
            signaled_procs = []

            class FakeLiveProc:
                def __init__(self):
                    self.stdout = mock.MagicMock()
                def poll(self):
                    return 0
                def wait(self):
                    return 0

            fake_live_proc = FakeLiveProc()
            with (
                mock.patch.dict(ytdlp_host.JOBS, {live_jid: live_job}, clear=False),
                mock.patch.object(ytdlp_host, "RUNNING_JOB_IDS", {live_jid}),
                mock.patch.object(ytdlp_host, "ACTIVE_PROCS", {}),
                mock.patch.object(ytdlp_host, "LIVE_STOPPING_JOBS", set()),
                mock.patch.object(ytdlp_host, "LIVE_SIGNALED_PROCS", {}),
                mock.patch.object(ytdlp_host, "_emit_job"),
                mock.patch.object(ytdlp_host, "_graceful_stop_live_proc", side_effect=lambda p: signaled_procs.append(p)),
                mock.patch.object(ytdlp_host.subprocess, "Popen", return_value=fake_live_proc),
                mock.patch.object(ytdlp_host, "_iter_process_lines", return_value=iter([])),
            ):
                # Stop requested BEFORE proc exists in ACTIVE_PROCS
                stop_resp = ytdlp_host.handle_stop_live_download(live_jid)
                self.assertTrue(stop_resp.get("stopping"))
                self.assertEqual(signaled_procs, [])
                self.assertIn(live_jid, ytdlp_host.LIVE_STOPPING_JOBS)

                # Now _run_ytdlp_attempt spawns & registers proc -> must signal gracefully exactly once
                rc_live, _ = ytdlp_host._run_ytdlp_attempt(live_jid, live_job, ["yt-dlp"], {})
                self.assertEqual(rc_live, 0)
                self.assertEqual(signaled_procs, [fake_live_proc])
                self.assertNotIn(live_jid, ytdlp_host.LIVE_SIGNALED_PROCS)

            # 5) [MED #5, #7, LOW #10, #12] Per-file trim shifts, public view/cancel/resume cleanup, muxer map, CRLF .bat
            self.assertEqual(ytdlp_host._FFMPEG_MUXER_BY_EXT.get(".ts"), "mpegts")
            self.assertEqual(ytdlp_host._FFMPEG_MUXER_BY_EXT.get(".mka"), "matroska")
            bat_path = os.path.join(os.path.dirname(ytdlp_host.__file__), "ytdlp_host.bat")
            with open(bat_path, "rb") as bf:
                bat_raw = bf.read()
            self.assertIn(b"\r\n", bat_raw)
            self.assertNotIn(b"\n", bat_raw.replace(b"\r\n", b""))

            pub = ytdlp_host._job_public_view({
                "id": "pub1",
                "ai_subs_stage_done": ["a.mp4"],
                "audio_trim_shift_sec": 1.2,
                "audio_trim_shifts": {"a": 1.2},
            })
            self.assertNotIn("ai_subs_stage_done", pub)
            self.assertNotIn("audio_trim_shift_sec", pub)
            self.assertNotIn("audio_trim_shifts", pub)

            multi_dir = os.path.join(tmp, "multi_trim")
            stage_mt = os.path.join(multi_dir, ".ytdlp_stage_mt")
            os.makedirs(stage_mt, exist_ok=True)
            for nm in ("Ch1.mp4", "Ch2.mp4"):
                with open(os.path.join(stage_mt, nm), "wb") as mf:
                    mf.write(b"mp4")
            with open(os.path.join(stage_mt, "Ch1.en.srt"), "w", encoding="utf-8") as sf1:
                sf1.write("1\n00:00:05,000 --> 00:00:07,000\nChapter 1\n\n")
            with open(os.path.join(stage_mt, "Ch2.en.srt"), "w", encoding="utf-8") as sf2:
                sf2.write("1\n00:00:05,000 --> 00:00:07,000\nChapter 2\n\n")
            moved_mt = ytdlp_host._finalize_staged_outputs(
                work_dir=stage_mt,
                target_dir=multi_dir,
                policy="rename",
                split_chapters=True,
                final_cand=None,
                cookie_file=None,
                save_subs_file=True,
                trim_shift_sec=3.0,
                trim_shifts_by_stem={"ch1": 3.0},
            )
            self.assertTrue(moved_mt)
            with open(os.path.join(multi_dir, "Ch1.en.srt"), "r", encoding="utf-8") as rf1:
                self.assertIn("00:00:02,000 --> 00:00:04,000", rf1.read())
            with open(os.path.join(multi_dir, "Ch2.en.srt"), "r", encoding="utf-8") as rf2:
                self.assertIn("00:00:05,000 --> 00:00:07,000", rf2.read())

            # 6) [MED #5] handle_cancel_download & handle_resume_download clear ai_subs_stage_done / audio_trim_shift_sec / audio_trim_shifts
            with (
                mock.patch.dict(ytdlp_host.JOBS, {}, clear=True),
                mock.patch.object(ytdlp_host, "JOB_QUEUE", []),
                mock.patch.object(ytdlp_host, "RUNNING_JOB_IDS", set()),
                mock.patch.object(ytdlp_host, "ACTIVE_PROCS", {}),
                mock.patch.object(ytdlp_host, "save_jobs"),
                mock.patch.object(ytdlp_host, "_emit_job"),
                mock.patch.object(ytdlp_host, "_schedule_queue"),
            ):
                ytdlp_host.JOBS["c_meta"] = {
                    "id": "c_meta",
                    "status": "paused",
                    "stage": "paused",
                    "rev": 1,
                    "download_dir": dl_dir,
                    "ai_subs_stage_done": ["a.mp4"],
                    "audio_trim_shift_sec": 1.5,
                    "audio_trim_shifts": {"a": 1.5},
                }
                ytdlp_host.handle_cancel_download("c_meta")
                for k in ("ai_subs_stage_done", "audio_trim_shift_sec", "audio_trim_shifts"):
                    self.assertNotIn(k, ytdlp_host.JOBS["c_meta"])

                ytdlp_host.JOBS["r_meta"] = {
                    "id": "r_meta",
                    "status": "failed",
                    "stage": "error",
                    "rev": 1,
                    "download_dir": dl_dir,
                    "params": {"url": "https://example.com/r"},
                    "ai_subs_stage_done": ["b.mp4"],
                    "audio_trim_shift_sec": 2.0,
                    "audio_trim_shifts": {"b": 2.0},
                }
                ytdlp_host.handle_resume_download("r_meta")
                for k in ("ai_subs_stage_done", "audio_trim_shift_sec", "audio_trim_shifts"):
                    self.assertNotIn(k, ytdlp_host.JOBS["r_meta"])

            # 7) [LOW #11] _whisper_worker cleans stage_dir in finally even on unexpected exception
            err_stage = os.path.join(dl_dir, ".ytdlp_sub_errclean")
            os.makedirs(err_stage, exist_ok=True)
            with (
                mock.patch.dict(
                    ytdlp_host.JOBS,
                    {
                        "sub_err1": {
                            "id": "sub_err1",
                            "status": "queued",
                            "stage": "queued",
                            "preset": "ai_subtitles",
                            "rev": 1,
                            "stage_dir": err_stage,
                            "params": {"source_media": vid_emb, "stage_dir": err_stage, "lang": "auto", "model": "small"},
                        }
                    },
                    clear=True,
                ),
                mock.patch.object(ytdlp_host, "RUNNING_JOB_IDS", set()),
                mock.patch.object(ytdlp_host, "WORKER_TOKENS", {}),
                mock.patch.object(ytdlp_host, "save_jobs"),
                mock.patch.object(ytdlp_host, "log"),
                mock.patch.object(ytdlp_host, "_emit_job"),
                mock.patch.object(ytdlp_host, "_schedule_queue"),
                mock.patch.object(ytdlp_host, "discover_tools", side_effect=RuntimeError("boom")),
            ):
                ytdlp_host._whisper_worker("sub_err1")
                self.assertEqual(ytdlp_host.JOBS["sub_err1"]["status"], "failed")
                self.assertFalse(os.path.exists(err_stage))
                self.assertIsNone(ytdlp_host.JOBS["sub_err1"].get("stage_dir"))

    def test_relative_output_template_preserves_special_directory_names(self):
        """Regression: --windows-filenames must not mutate ':' (macOS '/' folder names) or '%' in download_dir."""
        with tempfile.TemporaryDirectory() as root:
            dir_name = "audio_100% STOCK" if sys.platform == "win32" else "audio:video 100% STOCK"
            target_dir = os.path.join(root, dir_name)
            stage_dir = os.path.join(target_dir, ".ytdlp_stage_colontest")
            os.makedirs(stage_dir, exist_ok=True)

            # 1) _build_download_args emits relative -o and chapter: templates while keeping --windows-filenames
            tools = ytdlp_host.discover_tools()
            cmd = ytdlp_host._build_download_args(
                tools=tools,
                url="http://127.0.0.1:9/test.mp3",
                preset="audio_mp3",
                format_id=None,
                merge_audio=False,
                download_dir=stage_dir,
                use_aria2c=False,
                embed_subs=False,
                split_chapters=True,
                embed_thumbnail=False,
                custom_title="Test: File?",
            )
            self.assertIn("--windows-filenames", cmd)
            out_flags = [cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "-o"]
            self.assertEqual(len(out_flags), 2)
            self.assertTrue(out_flags[0].startswith("chapter:"))
            self.assertFalse(os.path.isabs(out_flags[0].split(":", 1)[1]))
            self.assertFalse(os.path.isabs(out_flags[1]))
            self.assertNotIn(dir_name, out_flags[1])

            # 2) _extract_relative_output_cwd prefers stage_dir, falls back to download_dir
            self.assertEqual(
                ytdlp_host._extract_relative_output_cwd(cmd, {"stage_dir": stage_dir, "download_dir": target_dir}),
                stage_dir,
            )
            self.assertEqual(
                ytdlp_host._extract_relative_output_cwd(cmd, {"stage_dir": None, "download_dir": target_dir}),
                target_dir,
            )

            # 3) parse_progress_line resolves relative paths against base_dir
            rel_job = {"id": "rel_p1", "status": "running", "stage": "starting", "progress": 0.0}
            self.assertTrue(ytdlp_host.parse_progress_line("[ExtractAudio] Destination: song.mp3", rel_job, base_dir=stage_dir))
            self.assertEqual(rel_job["final_file"], os.path.abspath(os.path.join(stage_dir, "song.mp3")))
            self.assertTrue(ytdlp_host.parse_progress_line("[download] song.mp3 has already been downloaded", rel_job, base_dir=stage_dir))
            self.assertIn(os.path.abspath(os.path.join(stage_dir, "song.mp3")), rel_job["staged_clip_files"])

            # 4) handle_save_thumbnail passes relative -o with cwd=work_dir for colon/'%' directory
            seen_thumb = {}

            def fake_thumb_run(tcmd, **kw):
                seen_thumb["cwd"] = kw.get("cwd")
                seen_thumb["out"] = tcmd[tcmd.index("-o") + 1]
                png_path = os.path.join(seen_thumb["cwd"], seen_thumb["out"].replace("%(ext)s", "png"))
                with open(png_path, "wb") as f:
                    f.write(b"\x89PNG\r\n\x1a\ncolon-dir-thumb")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with (
                mock.patch.object(ytdlp_host, "log"),
                mock.patch.dict(ytdlp_host.SETTINGS, {"download_dir": target_dir, "use_category_dirs": False, "conflict_policy": "rename"}),
                mock.patch.object(ytdlp_host, "discover_tools", return_value={"yt_dlp": "yt-dlp", "ffmpeg": None, "deno": None, "node": None}),
                mock.patch("subprocess.run", side_effect=fake_thumb_run),
            ):
                res_thumb = ytdlp_host.handle_save_thumbnail({"url": TEST_YT_URL, "title": "Cover: Test?"})
            self.assertFalse(os.path.isabs(seen_thumb["out"]))
            self.assertTrue(seen_thumb["cwd"].startswith(target_dir + os.sep))
            self.assertEqual(os.path.dirname(res_thumb["file"]), os.path.abspath(target_dir))
            self.assertTrue(os.path.isfile(res_thumb["file"]))
            if sys.platform != "win32":
                self.assertFalse(os.path.exists(os.path.join(root, dir_name.replace(":", "#"))))

            # 5) End-to-end real yt-dlp + ffmpeg download over localhost into colon/'%' directory
            if not tools.get("yt_dlp") or not tools.get("ffmpeg"):
                self.skipTest("yt-dlp or ffmpeg not available for live local regression test")

            import http.server
            import threading

            media_dir = os.path.join(root, "serve")
            os.makedirs(media_dir, exist_ok=True)
            src_mp3 = os.path.join(media_dir, "tone.mp3")
            subprocess.run(
                [
                    tools["ffmpeg"], "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-c:a", "libmp3lame", "-q:a", "4", src_mp3,
                ],
                check=True,
                capture_output=True,
            )

            class _QuietHandler(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *a, **kw):
                    super().__init__(*a, directory=media_dir, **kw)

                def log_message(self, format, *args):
                    return

            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
            port = httpd.server_address[1]
            srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            srv_thread.start()
            try:
                e2e_cmd = ytdlp_host._build_download_args(
                    tools=tools,
                    url=f"http://127.0.0.1:{port}/tone.mp3",
                    preset="audio_mp3",
                    format_id=None,
                    merge_audio=False,
                    download_dir=stage_dir,
                    use_aria2c=False,
                    embed_subs=False,
                    embed_thumbnail=False,
                    custom_title="Test: File?",
                )
                e2e_job = {
                    "id": "e2e_colon_1",
                    "status": "running",
                    "stage": "starting",
                    "progress": 0.0,
                    "download_dir": target_dir,
                    "stage_dir": stage_dir,
                }
                env = ytdlp_host.build_subprocess_env(tools)
                rc, tail = ytdlp_host._run_ytdlp_attempt("e2e_colon_1", e2e_job, e2e_cmd, env)
                self.assertEqual(rc, 0, f"yt-dlp failed: {tail}")
                self.assertTrue(e2e_job.get("final_file"), f"Missing final_file; tail={tail}")
                self.assertTrue(os.path.isabs(e2e_job["final_file"]))
                self.assertTrue(os.path.isfile(e2e_job["final_file"]), e2e_job["final_file"])
                self.assertTrue(ytdlp_host._is_within_dir(e2e_job["final_file"], stage_dir), e2e_job["final_file"])
                moved = ytdlp_host._finalize_staged_outputs(
                    work_dir=stage_dir,
                    target_dir=target_dir,
                    policy="rename",
                    split_chapters=False,
                    final_cand=e2e_job["final_file"],
                    cookie_file=None,
                    save_subs_file=False,
                )
                self.assertTrue(moved and os.path.isfile(moved), f"Finalize failed: {moved}")
                self.assertEqual(os.path.dirname(moved), os.path.abspath(target_dir))
                if sys.platform != "win32":
                    self.assertFalse(os.path.exists(os.path.join(root, dir_name.replace(":", "#"))))
                    self.assertEqual(sorted(os.listdir(root)), sorted([dir_name, "serve"]))
            finally:
                httpd.shutdown()
                httpd.server_close()
                srv_thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
