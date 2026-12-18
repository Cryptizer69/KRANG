"""Detached background turn workers, tailer relay, retract/stop, and follow-up queue."""
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import db, models, playbooks, prompts, review, state, turns, vault


def _record_bg_event(cid: str, ev_name: str, payload: dict) -> None:
    """Spiegelt delta's en live AI-stappen (activities/tools) in ACTIVE_BG_RUNS voor andere apparaten."""
    with state.ACTIVE_LOCK:
        st = state.ACTIVE_BG_RUNS.get(cid)
        if not st:
            return
        if ev_name == "delta":
            st["text"] += payload.get("text") or ""
        elif ev_name == "activity":
            acts = st.setdefault("activities", [])
            aid = payload.get("id")
            if aid:
                for i, cur in enumerate(acts):
                    if cur.get("id") == aid:
                        acts[i] = {**cur, **payload}
                        return
            acts.append(dict(payload))
        elif ev_name == "tool":
            t = {"name": payload.get("name") or "tool", "detail": payload.get("detail") or ""}
            st["tools"].append(t)
            acts = st.setdefault("activities", [])
            acts.append({
                "id": f"t-{len(acts)}",
                "icon": "⚙",
                "label": t["name"],
                "detail": t["detail"],
                "state": "done",
            })


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    stat_path = Path(f"/proc/{int(pid)}/stat")
    if stat_path.is_file():
        try:
            content = stat_path.read_text(encoding="utf-8", errors="replace")
            rp = content.rfind(")")
            if rp != -1:
                fields = content[rp + 1 :].split()
                if fields and fields[0] in ("Z", "X"):
                    return False
        except OSError:
            pass
    return True


def _cleanup_stale_runs(max_age: int = 3600) -> None:
    now = time.time()
    try:
        for p in state.RUNS_DIR.iterdir():
            if p.name.startswith(("events-", "worker-", "job-", "retract-")) and p.is_file():
                try:
                    if (now - p.stat().st_mtime) > max_age:
                        p.unlink(missing_ok=True)
                except OSError:
                    pass
    except OSError:
        pass


def _active_run_path(cid: str) -> Path:
    return state.RUNS_DIR / f"active-{cid}.json"


def _retract_note_path(cid: str) -> Path:
    return state.RUNS_DIR / f"retract-note-{cid}"


def _terminate_conv_worker(cid: str, retract: bool = False) -> bool:
    with state.ACTIVE_LOCK:
        st = dict(state.ACTIVE_BG_RUNS.get(cid) or {})
        proc = state.ACTIVE_PROCS.get(cid)
        if retract:
            state.RETRACTED.add(cid)
            state.RETRACT_NOTE.add(cid)
    if not st and _active_run_path(cid).is_file():
        try:
            st = json.loads(_active_run_path(cid).read_text(encoding="utf-8"))
        except Exception:
            st = {}
    if retract:
        try:
            _retract_note_path(cid).write_text("1", encoding="utf-8")
        except OSError:
            pass
        rp = st.get("retract_path")
        if rp:
            try:
                Path(rp).write_text("1", encoding="utf-8")
            except OSError:
                pass
    stopped = False
    wpid = int(st.get("worker_pid") or 0)
    if wpid and _pid_alive(wpid):
        # De worker start met start_new_session en is dus procesgroepleider: SIGTERM naar de hele
        # groep raakt ook de CLI en alles wat die heeft gestart (shells, tests, servers).
        try:
            if os.getpgid(wpid) == wpid:
                os.killpg(wpid, signal.SIGTERM)
            else:
                os.kill(wpid, signal.SIGTERM)
            stopped = True
        except OSError:
            try:
                os.kill(wpid, signal.SIGTERM)
                stopped = True
            except OSError:
                pass
    if proc and proc.poll() is None:
        try:
            proc.terminate()
            stopped = True
        except OSError:
            pass
    return stopped


def _attach_worker_tailer(
    active_info: dict,
    sub_queue: queue.Queue | None = None,
    replay_existing: bool = False,
) -> None:
    cid = active_info["cid"]
    run_id = active_info["run_id"]
    worker_pid = int(active_info.get("worker_pid") or 0)
    events_path = Path(active_info["events_path"])
    active_path = Path(active_info.get("active_path") or _active_run_path(cid))
    subscribers = [sub_queue] if sub_queue is not None else []

    with state.ACTIVE_LOCK:
        state.ACTIVE_BG_RUNS[cid] = {
            "running": True,
            "run_id": run_id,
            "worker_pid": worker_pid,
            "retract_path": active_info.get("retract_path") or "",
            "text": "",
            "tools": [],
            "activities": [],
            "started_at": int(active_info.get("started_at") or time.time() * 1000),
            "error": "",
            "subscribers": subscribers,
        }

    def tail():
        pos = 0
        buf = ""
        eof_seen = False
        was_retracted = False
        init_size = 0
        if replay_existing and events_path.is_file():
            try:
                init_size = events_path.stat().st_size
            except OSError:
                init_size = 0
        try:
            dead_polls = 0
            while not eof_seen:
                chunk = ""
                if events_path.is_file():
                    try:
                        with events_path.open("r", encoding="utf-8", errors="replace") as fh:
                            fh.seek(pos)
                            chunk = fh.read()
                            pos = fh.tell()
                    except OSError:
                        chunk = ""
                if chunk:
                    buf += chunk
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except Exception:
                            continue
                        ev_name = rec.get("event") or ""
                        payload = rec.get("data") if isinstance(rec.get("data"), dict) else {}
                        if ev_name == "__eof__":
                            eof_seen = True
                            was_retracted = bool(payload.get("retracted"))
                            break
                        replaying = replay_existing and (pos <= init_size)
                        if ev_name in ("delta", "tool", "activity"):
                            _record_bg_event(cid, ev_name, payload)
                        if not replaying:
                            if ev_name == "delta":
                                state.broadcast_event("run_delta", {"conv_id": cid, "text": payload.get("text") or ""})
                            elif ev_name == "tool":
                                state.broadcast_event("run_tool", {"conv_id": cid, "name": payload.get("name") or "tool", "detail": payload.get("detail") or ""})
                            elif ev_name == "activity":
                                state.broadcast_event("run_activity", {"conv_id": cid, "activity": payload})
                            elif ev_name == "artifact" and payload.get("path"):
                                state.broadcast_event("vault_updated", {"conv_id": cid, "path": payload["path"]})
                            elif ev_name == "title":
                                state.broadcast_event("conversations", {"conv_id": cid, "title": payload.get("title") or ""})
                            elif ev_name == "limits":
                                state.broadcast_event("limits", payload)
                            elif ev_name == "review":
                                state.broadcast_event("review_done", {"conv_id": cid, "msg_id": payload.get("msg_id"), "paths": list((payload.get("file_reviews") or {}).keys())})
                        with state.ACTIVE_LOCK:
                            st = state.ACTIVE_BG_RUNS.get(cid)
                            subs = list(st.get("subscribers") or []) if st else []
                        for sq in subs:
                            try:
                                sq.put((ev_name, payload))
                            except Exception:
                                pass
                    continue

                if not _pid_alive(worker_pid):
                    dead_polls += 1
                    if dead_polls >= 2:
                        break
                    time.sleep(0.15)
                else:
                    dead_polls = 0
                    time.sleep(0.08)
        finally:
            with state.ACTIVE_LOCK:
                st = state.ACTIVE_BG_RUNS.get(cid)
                subs = list(st.get("subscribers") or []) if st else []
                if st and st.get("run_id") == run_id:
                    state.ACTIVE_BG_RUNS.pop(cid, None)
            for sq in subs:
                try:
                    sq.put(None)
                except Exception:
                    pass
            try:
                if active_path.is_file():
                    cur = json.loads(active_path.read_text(encoding="utf-8"))
                    if cur.get("run_id") == run_id and not _pid_alive(int(cur.get("worker_pid") or 0)):
                        active_path.unlink(missing_ok=True)
            except Exception:
                pass
            if eof_seen or not _pid_alive(worker_pid):
                try:
                    events_path.unlink(missing_ok=True)
                except OSError:
                    pass
            err_path = state.RUNS_DIR / f"worker-{run_id}.err"
            try:
                if err_path.is_file() and err_path.stat().st_size == 0:
                    err_path.unlink(missing_ok=True)
            except OSError:
                pass
            _cleanup_stale_runs()
            state.broadcast_event("run_done", {"conv_id": cid})
            if not was_retracted:
                _drain_queue_if_needed(cid)

    threading.Thread(target=tail, daemon=True).start()


def spawn_turn_worker(job: dict) -> dict:
    import uuid
    run_id = uuid.uuid4().hex[:16]
    cid = job["cid"]
    job_path = state.RUNS_DIR / f"job-{run_id}.json"
    events_path = state.RUNS_DIR / f"events-{run_id}.jsonl"
    active_path = _active_run_path(cid)
    retract_path = state.RUNS_DIR / f"retract-{run_id}"
    err_path = state.RUNS_DIR / f"worker-{run_id}.err"

    full_job = {
        **job,
        "run_id": run_id,
        "events_path": str(events_path),
        "active_path": str(active_path),
        "retract_path": str(retract_path),
    }
    events_path.write_text("", encoding="utf-8")
    state._write_json_atomic(job_path, full_job)

    cmd = [sys.executable, str(state.BASE_DIR / "server.py"), "--worker", str(job_path)]
    if str(state.VAULT_DIR):
        cmd.extend(["--workspace", str(state.VAULT_DIR)])
    with open(err_path, "ab") as err_fh:
        proc = subprocess.Popen(
            cmd,
            cwd=str(state.BASE_DIR),
            env=db.cli_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err_fh,
            start_new_session=True,
            close_fds=True,
        )
    threading.Thread(target=proc.wait, daemon=True).start()

    active_info = {
        "run_id": run_id,
        "cid": cid,
        "worker_pid": proc.pid,
        "events_path": str(events_path),
        "active_path": str(active_path),
        "retract_path": str(retract_path),
        "started_at": int(time.time() * 1000),
    }
    state._write_json_atomic(active_path, active_info)
    return active_info


def reattach_running_workers() -> None:
    """Re-attaches tailer threads to any detached worker processes that survived a server restart."""
    _cleanup_stale_runs()
    for p in sorted(state.RUNS_DIR.glob("active-*.json")):
        try:
            info = json.loads(p.read_text(encoding="utf-8"))
            wpid = int(info.get("worker_pid") or 0)
            if _pid_alive(wpid):
                _attach_worker_tailer(info, sub_queue=None, replay_existing=True)
            else:
                p.unlink(missing_ok=True)
        except Exception:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass


def run_worker(job_path: Path) -> None:
    """Detached worker process: runs one agent turn to completion even if the HTTP server restarts."""
    db.init_db()
    job = json.loads(job_path.read_text(encoding="utf-8"))
    run_id = job["run_id"]
    cid = job["cid"]
    user_msg_id = job.get("user_msg_id")
    conv = job["conv"]
    text = job.get("text") or ""
    engine_text = job.get("engine_text") or text
    attachments = job.get("attachments") or []
    review_auto = bool(job.get("review_auto"))
    is_guarded_plan = bool(job.get("is_guarded_plan"))
    perm_override = job.get("perm_override")
    verbosity_override = job.get("verbosity_override")
    new_title = job.get("new_title") or conv.get("title") or "New chat"
    orig_title = job.get("orig_title") or conv.get("title") or "New chat"
    events_path = Path(job["events_path"])
    active_path = Path(job["active_path"])
    retract_path = Path(job["retract_path"])
    is_share = bool(job.get("is_share"))

    ev_lock = threading.Lock()
    was_retracted = False
    stop_event = threading.Event()
    byom_resp_ref: list = [None]

    def emit_w(ev_name: str, payload: dict):
        line = json.dumps({"event": ev_name, "data": payload}, ensure_ascii=False) + "\n"
        with ev_lock:
            with events_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()

    def _on_sigterm(_signum, _frame):
        stop_event.set()
        with state.ACTIVE_LOCK:
            p = state.ACTIVE_PROCS.get(cid)
        if p and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass
        resp = byom_resp_ref[0]
        if resp is not None:
            try:
                raw_sock = getattr(getattr(resp, "fp", None), "raw", None)
                sock = getattr(raw_sock, "_sock", None)
                if sock is not None:
                    sock.close()
                resp.close()
            except Exception:
                pass

    signal.signal(signal.SIGTERM, _on_sigterm)

    def _start_limits_refresh(sid: str = "") -> threading.Thread | None:
        eng = conv.get("engine") or ""
        if eng not in ("codex", "gemini"):
            return None
        def _run_lim():
            try:
                entry = models.refresh_codex_limits(sid) if eng == "codex" else models.refresh_gemini_limits(force=True)
                if entry:
                    emit_w("limits", entry)
            except Exception:
                pass
        th = threading.Thread(target=_run_lim, daemon=True)
        th.start()
        return th

    def handle_retract() -> bool:
        nonlocal was_retracted
        if not retract_path.is_file():
            return False
        was_retracted = True
        with db.get_db() as conn:
            if user_msg_id is not None:
                conn.execute("DELETE FROM messages WHERE id=?", (user_msg_id,))
            conn.execute("UPDATE conversations SET title=? WHERE id=?", (orig_title, cid))
        emit_w("retracted", {"ok": True})
        return True

    limits_thread: threading.Thread | None = None
    try:
        if not is_share:
            emit_w("meta", {"title": new_title, "engine": conv["engine"], "model": conv.get("model") or ""})
        turn_snapshot: dict = {}
        reply_text, new_sid, tools_used, changed_files = turns.stream_turn(
            conv, engine_text, attachments, emit_w,
            perm_override=perm_override,
            verbosity_override=verbosity_override,
            context_files=job.get("context_files") or [],
            stop_event=stop_event,
            retract_path=retract_path,
            byom_resp_ref=byom_resp_ref,
            playbook=job.get("playbook"),
            snapshot_out=turn_snapshot,
        )
        if handle_retract():
            return
        now_done = int(time.time())
        # Most recent changed file that still exists (a deleted file must not become the
        # chat's active artifact, or every switch to this chat tries to open it).
        def _exists(rel: str) -> bool:
            try:
                return bool(rel) and (state.VAULT_DIR / rel).resolve().is_file()
            except OSError:
                return False

        existing = [
            p for p in (
                (f.get("path") if isinstance(f, dict) else str(f)) for f in (changed_files or [])
            ) if _exists(p)
        ]
        prev_art = conv.get("active_artifact") or ""
        latest_art = existing[0] if existing else (prev_art if _exists(prev_art) else "")
        with db.get_db() as conn:
            assistant_id = conn.execute(
                """
                INSERT INTO messages(conv_id, role, content, attachments_json, tools_json, changed_files_json, snapshot_json, created_at)
                VALUES(?, 'assistant', ?, '[]', ?, ?, ?, ?)
                """,
                (
                    cid, reply_text,
                    json.dumps(tools_used, ensure_ascii=False),
                    json.dumps(changed_files, ensure_ascii=False),
                    json.dumps(turn_snapshot) if turn_snapshot else "",
                    now_done,
                ),
            ).lastrowid
            conn.execute(
                "UPDATE conversations SET engine_session_id=?, active_artifact=?, updated_at=? WHERE id=?",
                (new_sid, latest_art, now_done, cid),
            )
            db.record_engine_turn(conn, conv, new_sid, assistant_id)

        material, snippets, extra_hashes, file_map = review.collect_review_bundle(reply_text, changed_files)
        if is_guarded_plan and len((reply_text or "").strip()) > 20:
            plan_block = f"--- Proposed plan in Guarded mode ---\n{(reply_text or '').strip()[:20000]}"
            material = f"{plan_block}\n\n{material}" if material and changed_files else plan_block

        emit_w("done", {
            "msg_id": assistant_id,
            "has_code": bool(material),
            "guarded_plan": is_guarded_plan,
            "content": reply_text,
            "tools": tools_used,
            "changed_files": changed_files,
            "can_undo": bool(turn_snapshot),
            "suggestions": [],
            "title": new_title,
        })

        with db.get_db() as conn:
            trow = conn.execute("SELECT title_locked FROM conversations WHERE id=?", (cid,)).fetchone()
            asst_count = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE conv_id=? AND role='assistant'", (cid,)
            ).fetchone()[0]
        title_thread = None
        if trow and not trow["title_locked"] and (is_share or asst_count in (1, 3)):
            def _run_autotitle():
                try:
                    ai_title = prompts.generate_ai_title(cid, force=False)
                    if ai_title:
                        emit_w("title", {"conv_id": cid, "title": ai_title})
                except Exception:
                    pass
            title_thread = threading.Thread(target=_run_autotitle, daemon=True)
            title_thread.start()

        sug_thread = None
        if db.get_settings().get("suggestions_enabled", False):
            def _run_autosug():
                try:
                    ai_sugs = prompts.generate_ai_suggestions(cid)
                    emit_w("suggestions", {"conv_id": cid, "suggestions": ai_sugs})
                except Exception:
                    pass
            sug_thread = threading.Thread(target=_run_autosug, daemon=True)
            sug_thread.start()

        rev_ids = review.pick_reviewers(conv["engine"]) if ((review_auto or is_guarded_plan) and material) else []
        if rev_ids:
            try:
                rev_label = " + ".join(review.reviewer_display_name(r) for r in rev_ids)
                emit_w("review_start", {"msg_id": assistant_id, "reviewer": rev_label})
                rev = review.run_review(material, conv["engine"])
                saved = review.save_snippet_reviews(snippets, rev, conv["engine"], extra_hashes=extra_hashes, file_map=file_map)
                snippet_reviews = {k: v for k, v in saved.items() if not k.startswith("file:")}
                file_reviews = {rel_p: saved[fh] for fh, (rel_p, _) in file_map.items() if fh in saved}
                with db.get_db() as conn:
                    conn.execute(
                        "UPDATE messages SET review_json=? WHERE id=?",
                        (json.dumps(rev, ensure_ascii=False), assistant_id),
                    )
                emit_w("review", {"msg_id": assistant_id, **rev, "snippet_reviews": snippet_reviews, "file_reviews": file_reviews})
            except Exception:
                pass

        limits_thread = _start_limits_refresh(new_sid)

        if title_thread is not None:
            title_thread.join(timeout=26)
        if sug_thread is not None:
            sug_thread.join(timeout=22)
        if limits_thread is not None:
            limits_thread.join(timeout=12)
    except Exception as exc:
        if handle_retract():
            return
        limits_thread = _start_limits_refresh("")
        err = str(exc)
        emit_w("error", {
            "message": err,
            "is_limit": turns.is_limit_or_auth_error(err),
            "engine": conv["engine"],
            "retry_prompt": text,
            "retry_attachments": attachments,
            "failed_user_msg_id": user_msg_id,
        })
        try:
            with db.get_db() as conn:
                if is_share:
                    conn.execute(
                        "INSERT INTO messages(conv_id, role, content, attachments_json, tools_json, changed_files_json, created_at) "
                        "VALUES(?, 'assistant', ?, '[]', '[]', '[]', ?)",
                        (cid, f"⚠️ Error: {err}", int(time.time())),
                    )
                else:
                    conn.execute(
                        "INSERT INTO messages(conv_id, role, content, created_at) VALUES(?,?,?,?)",
                        (cid, "error", err, int(time.time())),
                    )
        except Exception:
            pass
        if limits_thread is not None:
            limits_thread.join(timeout=12)
    finally:
        emit_w("__eof__", {"retracted": was_retracted})
        try:
            if active_path.is_file():
                cur = json.loads(active_path.read_text(encoding="utf-8"))
                if cur.get("run_id") == run_id:
                    active_path.unlink(missing_ok=True)
        except Exception:
            pass
        for p in (job_path, retract_path):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass


def _run_share_turn_bg(
    cid: str,
    prompt_text: str,
    attachments: list[dict],
    done_event: threading.Event | None = None,
    result_box: dict | None = None,
    verbosity_override: str | None = None,
    user_msg_id: int | None = None,
    playbook_id: str | None = None,
) -> None:
    """Runs a /api/share or queued background turn via a detached worker so it survives server restarts.

    With user_msg_id set (queued turn from the composer) it behaves like a normal chat turn:
    Guarded plan + review, limit failover and Esc-retract all work."""
    sub_q: queue.Queue | None = queue.Queue() if (done_event is not None or result_box is not None) else None
    attached = False
    try:
        with db.get_db() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        if not row:
            return
        conv = dict(row)
        st_cfg = db.get_settings()
        from_queue = user_msg_id is not None
        pb = playbooks.get_playbook(playbook_id or "") if from_queue else None
        perm_override = pb["permission_mode"] if (pb and pb.get("permission_mode")) else None
        effective_perm = perm_override or (st_cfg.get("permission_mode") or "workspace")
        is_guarded_plan = bool(
            from_queue
            and effective_perm == "guarded"
            and not conv["engine"].startswith("byom-")
        )
        effective_verbosity = verbosity_override or (pb.get("verbosity") if (pb and pb.get("verbosity")) else None)
        active_info = spawn_turn_worker({
            "cid": cid,
            "user_msg_id": user_msg_id,
            "conv": conv,
            "text": prompt_text,
            "engine_text": prompt_text,
            "attachments": attachments,
            "review_auto": bool(st_cfg.get("review_auto")),
            "execute_approved": False,
            "is_guarded_plan": is_guarded_plan,
            "perm_override": perm_override,
            "verbosity_override": effective_verbosity,
            "new_title": conv["title"],
            "orig_title": conv["title"],
            "is_share": not from_queue,
            "playbook_id": pb["id"] if pb else None,
            "playbook": pb,
        })
        _attach_worker_tailer(active_info, sub_queue=sub_q, replay_existing=False)
        attached = True
        if sub_q is not None:
            while True:
                item = sub_q.get()
                if item is None:
                    break
                ev_name, payload = item
                if result_box is not None:
                    if ev_name == "done":
                        result_box["reply"] = payload.get("content") or ""
                        result_box["msg_id"] = payload.get("msg_id")
                    elif ev_name == "error":
                        result_box["error"] = f"Error: {payload.get('message') or 'failed'}"
    except Exception as exc:
        if result_box is not None and "error" not in result_box:
            result_box["error"] = f"Error: {exc}"
    finally:
        if not attached:
            with state.ACTIVE_LOCK:
                cur = state.ACTIVE_BG_RUNS.get(cid)
                if cur and not cur.get("run_id"):
                    state.ACTIVE_BG_RUNS.pop(cid, None)
        if done_event is not None:
            done_event.set()


def _drain_queue_if_needed(cid: str) -> bool:
    """Automatically starts the next queued items for cid once no run is active."""
    with state.ACTIVE_LOCK:
        if cid in state.ACTIVE_BG_RUNS:
            return False
        items = state.CONV_QUEUES.pop(cid, None)
        if not items:
            return False
        state.ACTIVE_BG_RUNS[cid] = {
            "running": True,
            "text": "",
            "tools": [],
            "activities": [],
            "started_at": int(time.time() * 1000),
            "error": "",
            "subscribers": [],
        }
    state.broadcast_event("queue_updated", {"conv_id": cid, "queue": []})
    combined_text = "\n\n".join((x.get("text") or "").strip() for x in items if (x.get("text") or "").strip())
    combined_atts: list[dict] = []
    for x in items:
        combined_atts.extend(vault._sanitize_attachments(x.get("attachments") or []))
    v_override = next(
        (x.get("verbosity_override") for x in reversed(items) if x.get("verbosity_override") in state.VALID_VERBOSITY_MODES),
        None,
    )
    pb_id = next(
        (x.get("playbook_id") for x in reversed(items) if isinstance(x.get("playbook_id"), str) and x.get("playbook_id")),
        None,
    )
    if not combined_text and not combined_atts:
        with state.ACTIVE_LOCK:
            state.ACTIVE_BG_RUNS.pop(cid, None)
        return False
    now = int(time.time())
    try:
        with db.get_db() as conn:
            row = conn.execute("SELECT id FROM conversations WHERE id=?", (cid,)).fetchone()
            if not row:
                with state.ACTIVE_LOCK:
                    state.ACTIVE_BG_RUNS.pop(cid, None)
                return False
            msg_id = conn.execute(
                "INSERT INTO messages(conv_id, role, content, attachments_json, created_at) VALUES(?, 'user', ?, ?, ?)",
                (cid, combined_text, json.dumps(combined_atts, ensure_ascii=False), now),
            ).lastrowid
            conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, cid))
        state.broadcast_event("run_start", {"conv_id": cid, "msg_id": msg_id})
        threading.Thread(
            target=_run_share_turn_bg,
            args=(cid, combined_text, combined_atts),
            kwargs={"verbosity_override": v_override, "user_msg_id": msg_id, "playbook_id": pb_id},
            daemon=True,
        ).start()
        return True
    except Exception:
        with state.ACTIVE_LOCK:
            state.ACTIVE_BG_RUNS.pop(cid, None)
        raise


def parse_chat_request(body: dict) -> dict:
    """Valideert de body van POST /chat. Contextbestanden moeten binnen de workspace bestaan (max 5)."""
    raw_v = body.get("verbosity_override")
    raw_replace_id = body.get("replace_user_msg_id")
    context_files: list[str] = []
    raw_ctx = body.get("context_files")
    for item in (raw_ctx[:5] if isinstance(raw_ctx, list) else []):
        if not isinstance(item, str) or not item.strip():
            continue
        try:
            cand = vault.safe_vault_path(item.strip())
        except ValueError:
            continue
        if cand.is_file():
            rel_cf = str(cand.relative_to(state.VAULT_DIR))
            if rel_cf not in context_files:
                context_files.append(rel_cf)
    raw_pb = body.get("playbook_id")
    pb = playbooks.get_playbook(raw_pb) if isinstance(raw_pb, str) and raw_pb.strip() else None
    return {
        "text": body.get("message") or "",
        "attachments": vault._sanitize_attachments(body.get("attachments") or []),
        "review_auto": bool(body.get("review_auto")),
        "execute_approved": bool(body.get("execute_approved")),
        "verbosity_override": raw_v if raw_v in state.VALID_VERBOSITY_MODES else None,
        "replace_user_msg_id": int(raw_replace_id) if isinstance(raw_replace_id, int) and raw_replace_id > 0 else None,
        "context_files": context_files,
        "playbook_id": pb["id"] if pb else None,
    }


def record_user_turn(cid: str, req: dict) -> tuple[dict, int, str] | None:
    """Slaat het user-bericht op (vervangt eventueel het vorige bij een retry) en zet de titel.
    Geeft (conv, user_msg_id, new_title) terug, of None als het gesprek niet bestaat."""
    text, attachments = req["text"], req["attachments"]
    replace_id = req.get("replace_user_msg_id")
    with db.get_db() as conn:
        conv_row = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        if not conv_row:
            return None
        conv = dict(conv_row)
        msg_count = conn.execute("SELECT COUNT(*) FROM messages WHERE conv_id=?", (cid,)).fetchone()[0]
        prev_row = conn.execute(
            "SELECT content, changed_files_json FROM messages WHERE conv_id=? AND role='assistant' ORDER BY id DESC LIMIT 1",
            (cid,),
        ).fetchone()
        prev_kind = "empty"
        if prev_row:
            prev_kind = prompts.classify_reply_kind(
                prev_row["content"] or "", json.loads(prev_row["changed_files_json"] or "[]")
            )
        now = int(time.time())
        if replace_id is not None:
            last_row = conn.execute(
                "SELECT id, role FROM messages WHERE conv_id=? ORDER BY id DESC LIMIT 1",
                (cid,),
            ).fetchone()
            if last_row and int(last_row["id"]) == replace_id and last_row["role"] == "user":
                conn.execute("DELETE FROM messages WHERE id=?", (replace_id,))
        user_msg_id = conn.execute(
            "INSERT INTO messages(conv_id, role, content, attachments_json, created_at) VALUES(?,?,?,?,?)",
            (cid, "user", text, json.dumps(attachments, ensure_ascii=False), now),
        ).lastrowid
        new_title = conv["title"]
        if not conv.get("title_locked") and (msg_count == 0 or conv["title"] in ("Nieuw gesprek", "New chat")):
            new_title = prompts.make_title(text, attachments)
            conn.execute("UPDATE conversations SET title=?, updated_at=? WHERE id=?", (new_title, now, cid))
        else:
            conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, cid))
    prompts.record_prompt_usage(conv.get("topic") or "general", text, prev_kind)
    return conv, user_msg_id, new_title


def build_chat_job(cid: str, conv: dict, req: dict, user_msg_id: int, new_title: str) -> dict:
    """Workerjob voor een chatbeurt. Guarded: plan zonder uitvoerrechten, tenzij de gebruiker het plan goedkeurde."""
    execute_approved = req["execute_approved"]
    cur_perm = db.get_settings().get("permission_mode") or "workspace"
    pb = playbooks.get_playbook(req.get("playbook_id") or "")
    if execute_approved:
        perm_override = "workspace"
    elif pb and pb.get("permission_mode"):
        perm_override = pb["permission_mode"]
    else:
        perm_override = None
    effective_perm = perm_override or cur_perm
    is_guarded_plan = effective_perm == "guarded" and not execute_approved and not conv["engine"].startswith("byom-")
    verbosity_override = req["verbosity_override"] or (pb.get("verbosity") if (pb and pb.get("verbosity")) else None)
    rn_file = _retract_note_path(cid)
    has_retract_note = (cid in state.RETRACT_NOTE) or rn_file.is_file()
    state.RETRACT_NOTE.discard(cid)
    try:
        rn_file.unlink(missing_ok=True)
    except OSError:
        pass
    text = req["text"]
    return {
        "cid": cid,
        "user_msg_id": user_msg_id,
        "conv": conv,
        "text": text,
        "engine_text": (state.RETRACT_PREFIX + text) if has_retract_note else text,
        "attachments": req["attachments"],
        "review_auto": req["review_auto"],
        "execute_approved": execute_approved,
        "is_guarded_plan": is_guarded_plan,
        "perm_override": perm_override,
        "verbosity_override": verbosity_override,
        "new_title": new_title,
        "orig_title": conv["title"],
        "is_share": False,
        "context_files": req["context_files"],
        "playbook_id": pb["id"] if pb else None,
        "playbook": pb,
    }
