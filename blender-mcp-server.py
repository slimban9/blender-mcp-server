#!/usr/bin/env python3
"""
MCP stdio server for Blender.
Exposes tools to run Python inside Blender, query info, render, and launch the GUI.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import traceback
from typing import Any

BLENDER = os.environ.get(
    "BLENDER_EXE",
    "/home/slim/Downloads/blender-5.3.0-linux-x64/blender",
)
DEFAULT_TIMEOUT = int(os.environ.get("BLENDER_MCP_TIMEOUT", "300"))


def _send(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _result(req_id: Any, result: dict[str, Any]) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "result": result})


def _error(req_id: Any, code: int, message: str, data: Any = None) -> None:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    _send({"jsonrpc": "2.0", "id": req_id, "error": err})


def _text(s: str, is_error: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": s}]}
    if is_error:
        out["isError"] = True
    return out


def _run(cmd: list[str], timeout: int = DEFAULT_TIMEOUT, cwd: str | None = None) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=os.environ.copy(),
        )
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        # Trim very large outputs but keep useful tails/heads.
        limit = 12000
        def trim(s: str) -> str:
            if len(s) <= limit * 2:
                return s
            return s[:limit] + f"\n... [truncated {len(s) - limit*2} chars] ...\n" + s[-limit:]
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": trim(stdout),
            "stderr": trim(stderr),
            "command": cmd,
        }
    except subprocess.TimeoutExpired as e:
        return {
            "ok": False,
            "returncode": None,
            "stdout": (e.stdout or "") if isinstance(e.stdout, str) else "",
            "stderr": f"Timed out after {timeout}s",
            "command": cmd,
        }
    except Exception as e:
        return {"ok": False, "returncode": None, "stdout": "", "stderr": str(e), "command": cmd}


def _format_run(res: dict[str, Any]) -> str:
    parts = [
        f"exit_code: {res.get('returncode')}",
        f"ok: {res.get('ok')}",
    ]
    cmd = res.get("command")
    if cmd:
        parts.append("command: " + " ".join(cmd))
    stdout = (res.get("stdout") or "").rstrip()
    stderr = (res.get("stderr") or "").rstrip()
    if stdout:
        parts.append("STDOUT:\n" + stdout)
    if stderr:
        parts.append("STDERR:\n" + stderr)
    if not stdout and not stderr:
        parts.append("(no output)")
    return "\n".join(parts)


def tool_blender_info(_args: dict[str, Any]) -> dict[str, Any]:
    res = _run([BLENDER, "--version"], timeout=60)
    # Also report executable path.
    info = f"blender_executable: {BLENDER}\n" + _format_run(res)
    return _text(info, is_error=not res["ok"])


def tool_exec_python(args: dict[str, Any]) -> dict[str, Any]:
    code = args.get("code")
    if not isinstance(code, str) or not code.strip():
        return _text("Missing required argument: code (string)", is_error=True)
    blend_file = args.get("blend_file")
    background = args.get("background", True)
    save_as = args.get("save_as")
    timeout = int(args.get("timeout", DEFAULT_TIMEOUT))
    factory_startup = args.get("factory_startup", True)

    # Wrap code so exceptions are explicit and output is flushed.
    wrapper = r'''
import sys, traceback, os, json
try:
{user_code}
except Exception:
    traceback.print_exc()
    sys.exit(1)
'''
    indented = "\n".join("    " + line if line else "    " for line in code.splitlines())
    script = wrapper.format(user_code=indented)

    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as f:
        f.write(script)
        script_path = f.name

    try:
        cmd = [BLENDER]
        if background:
            cmd.append("--background")
        if factory_startup:
            cmd.append("--factory-startup")
        if blend_file:
            cmd.append(os.path.expanduser(str(blend_file)))
        cmd += ["--python", script_path]
        # If saving, ask blender to save after script via an extra expression.
        if save_as:
            save_path = os.path.expanduser(str(save_as))
            # Append a second python snippet to save.
            save_script = (
                "import bpy, os\n"
                f"os.makedirs(os.path.dirname({save_path!r}) or '.', exist_ok=True)\n"
                f"bpy.ops.wm.save_as_mainfile(filepath={save_path!r})\n"
                "print('SAVED_AS:', {0!r})\n".format(save_path)
            )
            with tempfile.NamedTemporaryFile("w", suffix="_save.py", delete=False, encoding="utf-8") as sf:
                sf.write(save_script)
                save_script_path = sf.name
            cmd += ["--python", save_script_path]
        else:
            save_script_path = None

        res = _run(cmd, timeout=timeout)
        out = _format_run(res)
        return _text(out, is_error=not res["ok"])
    finally:
        try:
            os.unlink(script_path)
        except Exception:
            pass
        try:
            if save_as and 'save_script_path' in locals() and save_script_path:
                os.unlink(save_script_path)
        except Exception:
            pass


def tool_run_script(args: dict[str, Any]) -> dict[str, Any]:
    script_path = args.get("script_path")
    if not isinstance(script_path, str) or not script_path.strip():
        return _text("Missing required argument: script_path (string)", is_error=True)
    script_path = os.path.expanduser(script_path)
    if not os.path.exists(script_path):
        return _text(f"Script not found: {script_path}", is_error=True)
    blend_file = args.get("blend_file")
    background = args.get("background", True)
    timeout = int(args.get("timeout", DEFAULT_TIMEOUT))
    factory_startup = args.get("factory_startup", True)
    script_args = args.get("script_args", [])
    if isinstance(script_args, str):
        script_args = [script_args]
    if not isinstance(script_args, list):
        return _text("script_args must be a list of strings", is_error=True)

    cmd = [BLENDER]
    if background:
        cmd.append("--background")
    if factory_startup:
        cmd.append("--factory-startup")
    if blend_file:
        cmd.append(os.path.expanduser(str(blend_file)))
    cmd += ["--python", script_path]
    if script_args:
        cmd += ["--"] + [str(a) for a in script_args]
    res = _run(cmd, timeout=timeout)
    return _text(_format_run(res), is_error=not res["ok"])


def tool_render(args: dict[str, Any]) -> dict[str, Any]:
    blend_file = args.get("blend_file")
    output = args.get("output")
    frame = args.get("frame")
    frame_start = args.get("frame_start")
    frame_end = args.get("frame_end")
    animation = bool(args.get("animation", False))
    engine = args.get("engine")
    timeout = int(args.get("timeout", DEFAULT_TIMEOUT))
    factory_startup = args.get("factory_startup", True)

    cmd = [BLENDER, "--background"]
    if factory_startup:
        cmd.append("--factory-startup")
    if blend_file:
        cmd.append(os.path.expanduser(str(blend_file)))
    if output:
        cmd += ["-o", os.path.expanduser(str(output))]
    if engine:
        cmd += ["-E", str(engine)]
    if frame_start is not None:
        cmd += ["-s", str(int(frame_start))]
    if frame_end is not None:
        cmd += ["-e", str(int(frame_end))]
    if frame is not None:
        cmd += ["-f", str(int(frame))]
    elif animation:
        cmd += ["-a"]
    else:
        # Default: render a single frame (1) if nothing specified.
        cmd += ["-f", "1"]

    res = _run(cmd, timeout=timeout)
    return _text(_format_run(res), is_error=not res["ok"])


def tool_open_gui(args: dict[str, Any]) -> dict[str, Any]:
    blend_file = args.get("blend_file")
    python_script = args.get("python_script")
    cmd = [BLENDER]
    if blend_file:
        cmd.append(os.path.expanduser(str(blend_file)))
    if python_script:
        cmd += ["--python", os.path.expanduser(str(python_script))]
    try:
        # Launch detached so MCP call returns immediately.
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=os.environ.copy(),
        )
        return _text(f"Launched Blender GUI (pid {proc.pid}).\ncommand: {' '.join(cmd)}")
    except Exception as e:
        return _text(f"Failed to launch Blender: {e}", is_error=True)


def tool_list_blend_files(args: dict[str, Any]) -> dict[str, Any]:
    root = os.path.expanduser(str(args.get("directory", ".")))
    limit = int(args.get("limit", 200))
    matches: list[str] = []
    for dirpath, _dirs, files in os.walk(root):
        # Skip heavy/hidden dirs a bit.
        base = os.path.basename(dirpath)
        if base in {".git", "__pycache__", "node_modules"}:
            continue
        for name in files:
            if name.lower().endswith(".blend"):
                matches.append(os.path.join(dirpath, name))
                if len(matches) >= limit:
                    return _text("\n".join(matches) + f"\n... (limited to {limit})")
    if not matches:
        return _text(f"No .blend files found under {root}")
    return _text("\n".join(matches))


TOOLS = [
    {
        "name": "blender_get_info",
        "description": "Return Blender executable path and version information.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "blender_exec_python",
        "description": (
            "Execute Python code inside Blender. Runs Blender (background by default) with a temp script. "
            "Use this to create/modify scenes, import/export, inspect bpy data, etc. "
            "Set blend_file to open an existing .blend first. Set save_as to save the result. "
            "Print results from Python to make them visible in the output."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Python code to run inside Blender (bpy available)."},
                "blend_file": {"type": "string", "description": "Optional .blend file to open before running code."},
                "save_as": {"type": "string", "description": "Optional path to save the .blend file after code runs."},
                "background": {"type": "boolean", "description": "Run in background mode (default true).", "default": True},
                "factory_startup": {"type": "boolean", "description": "Use --factory-startup for clean state (default true).", "default": True},
                "timeout": {"type": "integer", "description": "Timeout in seconds (default 300).", "default": 300},
            },
            "required": ["code"],
            "additionalProperties": False,
        },
    },
    {
        "name": "blender_run_script",
        "description": "Run an existing Python script file inside Blender.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "script_path": {"type": "string", "description": "Path to the .py script to run."},
                "blend_file": {"type": "string", "description": "Optional .blend file to open before running."},
                "script_args": {"type": "array", "items": {"type": "string"}, "description": "Arguments passed after -- to the script."},
                "background": {"type": "boolean", "default": True},
                "factory_startup": {"type": "boolean", "default": True},
                "timeout": {"type": "integer", "default": 300},
            },
            "required": ["script_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "blender_render",
        "description": "Render a frame or animation from a .blend file (or default scene) using Blender CLI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "blend_file": {"type": "string", "description": "Optional .blend file to render."},
                "output": {"type": "string", "description": "Output path/pattern (Blender -o)."},
                "frame": {"type": "integer", "description": "Single frame to render (-f)."},
                "frame_start": {"type": "integer", "description": "Start frame (-s), for animation."},
                "frame_end": {"type": "integer", "description": "End frame (-e), for animation."},
                "animation": {"type": "boolean", "description": "Render animation (-a) instead of a single frame.", "default": False},
                "engine": {"type": "string", "description": "Render engine (e.g. CYCLES, BLENDER_EEVEE)."},
                "factory_startup": {"type": "boolean", "default": True},
                "timeout": {"type": "integer", "default": 300},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "blender_open_gui",
        "description": "Launch Blender GUI (non-blocking). Optionally open a .blend file or run a Python script on startup.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "blend_file": {"type": "string", "description": "Optional .blend file to open."},
                "python_script": {"type": "string", "description": "Optional Python script to run on startup."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "blender_list_blend_files",
        "description": "List .blend files under a directory (recursive).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Directory to search (default: current working directory).", "default": "."},
                "limit": {"type": "integer", "description": "Max results (default 200).", "default": 200},
            },
            "additionalProperties": False,
        },
    },
]

HANDLERS = {
    "blender_get_info": tool_blender_info,
    "blender_exec_python": tool_exec_python,
    "blender_run_script": tool_run_script,
    "blender_render": tool_render,
    "blender_open_gui": tool_open_gui,
    "blender_list_blend_files": tool_list_blend_files,
}


def handle_request(req: dict[str, Any]) -> None:
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    # Notifications (no id) we can ignore safely.
    if method == "initialize":
        _result(req_id, {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "blender-mcp", "version": "0.1.0"},
        })
        return

    if method == "notifications/initialized":
        return

    if method == "ping":
        _result(req_id, {})
        return

    if method == "tools/list":
        _result(req_id, {"tools": TOOLS})
        return

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        handler = HANDLERS.get(name)
        if not handler:
            _result(req_id, _text(f"Unknown tool: {name}", is_error=True))
            return
        try:
            res = handler(arguments)
            _result(req_id, res)
        except Exception as e:
            tb = traceback.format_exc()
            _result(req_id, _text(f"Tool error: {e}\n{tb}", is_error=True))
        return

    # Unknown method
    if req_id is not None:
        _error(req_id, -32601, f"Method not found: {method}")


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as e:
            # Cannot respond without id; log to stderr.
            sys.stderr.write(f"Invalid JSON: {e}\n")
            sys.stderr.flush()
            continue
        try:
            handle_request(req)
        except Exception as e:
            req_id = req.get("id") if isinstance(req, dict) else None
            tb = traceback.format_exc()
            sys.stderr.write(tb + "\n")
            sys.stderr.flush()
            if req_id is not None:
                _error(req_id, -32603, f"Internal error: {e}", {"traceback": tb})


if __name__ == "__main__":
    main()
