#!/usr/bin/env bash
# Non-blocking Mesen2-Diz pilot. ROM is read-only; game battery data is isolated in a disposable RUNNER_TEMP folder.
set +e

REPORT="$RUNNER_TEMP/mesen2-diz-ipc-probe.json"
TRACE_REPORT="$RUNNER_TEMP/mesen2-diz-worldmap-flag-trace.json"
TRACE_STATUS="not_run"
NAME_ENTRY_REPORT="$RUNNER_TEMP/mesen2-diz-name-entry-state-probe.json"
NAME_ENTRY_STATUS="not_run"
SOURCE_AUDIT="$RUNNER_TEMP/mesen2-diz-source-audit.json"
LAUNCH_DIAG="$RUNNER_TEMP/mesen2-diz-launch-diagnostics.log"
: > "$LAUNCH_DIAG"
exec > >(tee -a "$LAUNCH_DIAG") 2>&1
ZIP="$RUNNER_TEMP/Mesen2-Diz-Linux-x64.zip"
APP_DIR="$RUNNER_TEMP/Mesen2-Diz"
MESEN_HOME="$RUNNER_TEMP/mesen2-diz-home"
XDG_DIR="$MESEN_HOME/.config"
XDG_DATA_HOME="$MESEN_HOME/.local/share"
SAVE_DATA_DIR="$RUNNER_TEMP/mesen2-diz-save-data"
SAVE_STATE_DIR="$RUNNER_TEMP/mesen2-diz-save-states"
ROM="${MESEN2_DIZ_ROM_PATH:-$RUNNER_TEMP/ruin-arm-name-entry-worldmap-combined.sfc}"
EXPECTED_ROM_SHA256="${MESEN2_DIZ_EXPECTED_SHA256:-8e09cd827a19c7b8dccdbd41adeda3b8ef3213acf26c98a40e1fefa0694e3c92}"
TRACE_SCENARIO="${MESEN2_DIZ_SCENARIO_PATH:-private-project/nextgen/games/ruin-arm-zhTW/qa/ruin-arm-worldmap-natural-control-semantics-v3.json}"
SKIP_NAME_ENTRY_PROBE="${MESEN2_DIZ_SKIP_NAME_ENTRY_PROBE:-0}"
FRAME_CHUNK="${MESEN2_DIZ_FRAME_CHUNK:-300}"
TRACE_TIMEOUT_SECONDS="${MESEN2_DIZ_TRACE_TIMEOUT_SECONDS:-900}"
ASSET_SHA256="81a97a6e505848146f4d8a2a8a4f742c8ee74d26d63e948fa2543067e34eea8e"
STATUS="failed_before_ipc_probe"
REASON=""
MESEN_PID=""

# Record whether the v2.1.1g source tag actually calls the IPC server startup method.
python - <<'PY' "$SOURCE_AUDIT"
import json, re, sys
from pathlib import Path

root = Path("mesen2-diz-source")
hits = []
if root.exists():
    for source in root.rglob("*.cs"):
        try:
            content = source.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for number, line in enumerate(content.splitlines(), 1):
            if re.search(r"IpcServer\.(Start|RestartForRom)\s*\(", line):
                hits.append({
                    "file": source.relative_to(root).as_posix(),
                    "line": number,
                    "text": line.strip(),
                })
report = {
    "repository": "danielburgess/Mesen2-Diz",
    "release_tag": "v2.1.1g",
    "source_checkout_present": root.exists(),
    "ipc_server_start_call_count": len(hits),
    "ipc_server_start_calls": hits,
    "note": "Static source check only; runtime IPC connection is tested separately.",
}
Path(sys.argv[1]).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
PY

if [ ! -s "$SOURCE_AUDIT" ]; then
  printf '%s\n' '{"ipc_server_start_call_count":null,"note":"Source audit did not produce output."}' > "$SOURCE_AUDIT"
fi

if [ ! -f "$ROM" ]; then
  REASON="The SHA-verified combined candidate ROM was not present in RUNNER_TEMP."
else
  NEED_GUI_DEPS=0
  if ! command -v xvfb-run >/dev/null 2>&1; then
    NEED_GUI_DEPS=1
  fi
  if ! command -v xdotool >/dev/null 2>&1; then
    NEED_GUI_DEPS=1
  fi
  for library in "libSDL2-2.0.so.0" "libopenal.so.1" "libfontconfig.so.1" "libfreetype.so.6"; do
    if ! ldconfig -p 2>/dev/null | grep -Fq "$library"; then
      NEED_GUI_DEPS=1
    fi
  done
  if [ "$NEED_GUI_DEPS" -eq 1 ]; then
    sudo apt-get update
    sudo apt-get install -y xvfb xdotool libSDL2-2.0-0 libfontconfig1 libfreetype6 libopenal1 unzip
  fi
fi

if [ -z "$REASON" ] && [ ! -f "$ROM" ]; then
  REASON="Candidate ROM disappeared before Mesen2-Diz launch."
fi
if [ -z "$REASON" ] && ! command -v xvfb-run >/dev/null 2>&1; then
  REASON="Unable to install xvfb-run and SDL2 runtime dependencies."
fi

if [ -z "$REASON" ]; then
  if ! curl -fL --retry 2 --retry-delay 2 \
    "https://github.com/danielburgess/Mesen2-Diz/releases/download/v2.1.1g/Mesen2-Diz-Linux-x64.zip" \
    -o "$ZIP"; then
    REASON="Could not download the pinned Mesen2-Diz Linux release asset."
  elif [ "$(sha256sum "$ZIP" | awk '{print $1}')" != "$ASSET_SHA256" ]; then
    REASON="Mesen2-Diz release asset SHA-256 mismatch."
  elif ! unzip -q "$ZIP" -d "$APP_DIR"; then
    REASON="Could not extract the verified Mesen2-Diz Linux release archive."
  fi
fi

if [ -z "$REASON" ]; then
  rm -rf "$SAVE_DATA_DIR" "$SAVE_STATE_DIR" "$MESEN_HOME"
  mkdir -p "$MESEN_HOME/.config/Mesen2" "$MESEN_HOME/.local/share" "$SAVE_DATA_DIR" "$SAVE_STATE_DIR"

  MESEN_EXE="$(find "$APP_DIR" -maxdepth 4 -type f \( -name Mesen -o -name Mesen2-Diz \) -perm -u+x | head -n 1)"
  MESEN_DLL="$(find "$APP_DIR" -maxdepth 4 -type f -name Mesen.dll | head -n 1)"

  MESEN_CONFIG_DIR="$XDG_DIR/Mesen2"
  if [ -n "$MESEN_EXE" ]; then
    MESEN_CONFIG_DIR="$(dirname "$MESEN_EXE")"
  fi
  mkdir -p "$MESEN_CONFIG_DIR"
  cat > "$MESEN_CONFIG_DIR/settings.json" <<JSON
{
  "Preferences": {
    "OverrideSaveDataFolder": true,
    "SaveDataFolder": "$SAVE_DATA_DIR",
    "OverrideSaveStateFolder": true,
    "SaveStateFolder": "$SAVE_STATE_DIR",
    "EnableAutoSaveState": false,
    "EnableRewind": false
  },
  "Debug": {
    "Debugger": {
      "OpenOnGameLoad": true,
      "UnidentifiedBlockDisplay": 2,
      "VerifiedDataDisplay": 2
    },
    "Ipc": {
      "Enabled": true,
      "PipeName": "RuinArmMesen2DizProbe",
      "DisconnectOnRomLoad": false,
      "MemoryWatchRingSize": 65536
    }
  }
}
JSON
  cp "$MESEN_CONFIG_DIR/settings.json" "$MESEN_HOME/.config/Mesen2/settings.json"

  export HOME="$MESEN_HOME"
  export XDG_CONFIG_HOME="$MESEN_HOME/.config"
  export XDG_DATA_HOME="$MESEN_HOME/.local/share"
  export XDG_DATA_DIRS="/usr/local/share:/usr/share"
  echo "Mesen2-Diz HOME=$HOME"
  echo "Mesen2-Diz config=$MESEN_CONFIG_DIR/settings.json"
  echo "Mesen2-Diz debugger auto-open setting:"
  grep -n '"OpenOnGameLoad"\|"PipeName"\|"Enabled"' "$MESEN_CONFIG_DIR/settings.json"

  if [ -n "$MESEN_EXE" ]; then
    xvfb-run -a "$MESEN_EXE" --noaudio --noinput --doNotSaveSettings "$ROM" \
      > "$RUNNER_TEMP/mesen2-diz-runtime.log" 2>&1 &
    MESEN_PID=$!
    echo "$MESEN_PID" > "$RUNNER_TEMP/mesen2-diz.pid"
  elif [ -n "$MESEN_DLL" ]; then
    xvfb-run -a dotnet "$MESEN_DLL" --noaudio --noinput --doNotSaveSettings "$ROM" \
      > "$RUNNER_TEMP/mesen2-diz-runtime.log" 2>&1 &
    MESEN_PID=$!
    echo "$MESEN_PID" > "$RUNNER_TEMP/mesen2-diz.pid"
  else
    REASON="Verified release archive did not contain a Mesen Linux executable or Mesen.dll."
  fi
fi

if [ -z "$REASON" ] && [ -n "$MESEN_PID" ]; then
  echo "$MESEN_PID" > "$RUNNER_TEMP/mesen2-diz.pid"
  echo "Mesen2-Diz expected portable settings: $MESEN_CONFIG_DIR/settings.json"
  echo "Mesen2-Diz HOME config: $MESEN_HOME/.config/Mesen2/settings.json"
  echo "Debugger/IPC settings readback:"
  grep -n '"OpenOnGameLoad"\|"PipeName"\|"Enabled"' "$MESEN_CONFIG_DIR/settings.json" || true
  sleep 10
  if ! kill -0 "$MESEN_PID" 2>/dev/null; then
    REASON="Mesen2-Diz exited before the IPC probe; inspect the runtime log."
  else
    PIPE_PATH="/tmp/CoreFxPipe_RuinArmMesen2DizProbe"
    for attempt in $(seq 1 20); do
      if [ -S "$PIPE_PATH" ]; then break; fi
      sleep 1
    done
    if [ ! -S "$PIPE_PATH" ] && command -v xdotool >/dev/null 2>&1; then
      WINDOW_IDS="$(xdotool search --onlyvisible --name '.*' 2>/dev/null || true)"
      echo "Visible X11 windows before Ctrl+D fallback:"
      while IFS= read -r window_id; do
        [ -n "$window_id" ] || continue
        window_title="$(xdotool getwindowname "$window_id" 2>/dev/null || true)"
        window_class="$(xdotool getwindowclassname "$window_id" 2>/dev/null || true)"
        echo "Window $window_id title=[$window_title] class=[$window_class]"
      done <<< "$WINDOW_IDS"
      MAIN_WINDOWS="$(while IFS= read -r window_id; do
        [ -n "$window_id" ] || continue
        window_title="$(xdotool getwindowname "$window_id" 2>/dev/null || true)"
        window_class="$(xdotool getwindowclassname "$window_id" 2>/dev/null || true)"
        case "$window_title $window_class" in
          *Mesen*|*Ruin*Arm*|*Mesen2-Diz*) echo "$window_id" ;;
        esac
      done <<< "$WINDOW_IDS" | awk '!seen[$0]++')"
      if [ -n "$MAIN_WINDOWS" ]; then
        echo "IPC pipe absent; opening Debugger with the documented Ctrl+D shortcut."
        while IFS= read -r window_id; do
          [ -n "$window_id" ] || continue
          window_title="$(xdotool getwindowname "$window_id" 2>/dev/null || true)"
          window_class="$(xdotool getwindowclassname "$window_id" 2>/dev/null || true)"
          echo "Sending Ctrl+D to window $window_id ($window_title / $window_class)"
          xdotool windowfocus "$window_id" 2>/dev/null || true
          xdotool key --window "$window_id" --clearmodifiers ctrl+d || true
        done <<< "$MAIN_WINDOWS"
        for attempt in $(seq 1 15); do
          if [ -S "$PIPE_PATH" ]; then break; fi
          sleep 1
        done
      else
        echo "No visible Mesen/Ruin Arm window matched the Ctrl+D target filter."
      fi
    fi
    if [ -S "$PIPE_PATH" ]; then
      echo "Mesen2-Diz IPC pipe is present: $PIPE_PATH"
    else
      echo "Mesen2-Diz IPC pipe is absent after auto-open and Ctrl+D fallback."
      echo "Processes:"
      ps -eo pid,args | grep -E '[M]esen|[d]otnet' || true
      echo "Visible windows:"
      if command -v xdotool >/dev/null 2>&1; then
        for window_id in $(xdotool search --onlyvisible --name '.*' 2>/dev/null || true); do
          echo "$window_id $(xdotool getwindowname "$window_id" 2>/dev/null || true)"
        done
      fi
      echo "Named pipes:"
      find /tmp -maxdepth 1 -name 'CoreFxPipe*' -printf '%f %y\n' 2>/dev/null || true
      echo "Portable settings path:"
      ls -l "$MESEN_CONFIG_DIR/settings.json" || true
      echo "Runtime log:"
      cat "$RUNNER_TEMP/mesen2-diz-runtime.log" 2>/dev/null || true
    fi
    AUX_PROBE_ARGS=()
    if [ -s "$RUNNER_TEMP/worldmap-aux-wram-reference-audit.json" ]; then
      AUX_PROBE_ARGS+=(--aux-wram-report "$RUNNER_TEMP/worldmap-aux-wram-reference-audit.json" --max-aux-wram-writers 32)
    fi
    python .github/scripts/mesen2_diz_ipc_probe.py \
      --rom "$ROM" \
      --expected-sha256 "$EXPECTED_ROM_SHA256" \
      --pipe-name "RuinArmMesen2DizProbe" \
      --timeout-seconds 45 \
      --out "$REPORT" \
      "${AUX_PROBE_ARGS[@]}"
    PROBE_RC=$?
    if [ "$PROBE_RC" -eq 0 ]; then
      STATUS="completed_read_only_smoke"
      if [ "$SKIP_NAME_ENTRY_PROBE" = "1" ]; then
        NAME_ENTRY_STATUS="skipped_by_configuration"
      else
        # Optional read-only name-entry probe used by the original combined candidate workflow.
        timeout --foreground --signal=TERM --kill-after=10s 300s \
          python .github/scripts/mesen2_diz_name_entry_state_probe.py \
          --rom "$ROM" \
          --expected-sha256 "$EXPECTED_ROM_SHA256" \
          --scenario "private-project/nextgen/games/ruin-arm-zhTW/qa/ruin-arm-name-entry-tab-control-probe-v1.json" \
          --pipe-name "RuinArmMesen2DizProbe" \
          --timeout-seconds 45 \
          --step-timeout-seconds 30 \
          --breakpoint-timeout-seconds 8 \
          --frame-chunk "$FRAME_CHUNK" \
          --out "$NAME_ENTRY_REPORT"
        NAME_ENTRY_RC=$?
        if [ "$NAME_ENTRY_RC" -eq 0 ]; then
          NAME_ENTRY_STATUS="completed_read_only_dispatch_probe"
        elif [ "$NAME_ENTRY_RC" -eq 124 ] || [ "$NAME_ENTRY_RC" -eq 137 ]; then
          NAME_ENTRY_STATUS="name_entry_probe_timed_out"
        else
          NAME_ENTRY_STATUS="name_entry_probe_failed"
        fi
      fi
      timeout --foreground --signal=TERM --kill-after=10s "$TRACE_TIMEOUT_SECONDS"s \
        python .github/scripts/mesen2_diz_worldmap_flag_trace.py \
        --rom "$ROM" \
        --expected-sha256 "$EXPECTED_ROM_SHA256" \
        --scenario "$TRACE_SCENARIO" \
        --pipe-name "RuinArmMesen2DizProbe" \
        --timeout-seconds 45 \
        --frame-chunk "$FRAME_CHUNK" \
        --save-data-sandbox "$SAVE_DATA_DIR" \
        --out "$TRACE_REPORT"
      TRACE_RC=$?
      if [ "$TRACE_RC" -eq 0 ]; then
        TRACE_STATUS="completed_natural_worldmap_flag_trace"
      elif [ "$TRACE_RC" -eq 124 ] || [ "$TRACE_RC" -eq 137 ]; then
        TRACE_STATUS="worldmap_flag_trace_timed_out"
        REASON="Mesen2-Diz world-map trace exceeded the ${TRACE_TIMEOUT_SECONDS}-second hard limit and was terminated."
      else
        TRACE_STATUS="worldmap_flag_trace_failed"
      fi
    else
      STATUS="ipc_probe_failed"
      TRACE_STATUS="not_run_due_to_ipc_probe_failure"
    fi
  fi
fi

if [ ! -s "$REPORT" ]; then
  python - "$REPORT" "$STATUS" "$REASON" <<'PY'
import json, sys
from pathlib import Path
report = {
    "schema_version": 1,
    "tool": "Mesen2-Diz",
    "probe_status": sys.argv[2],
    "failure": sys.argv[3] or "Probe did not produce a report.",
    "safety": {
        "rom_modified": False,
        "persistent_sram_untouched": True,
        "temporary_save_data_sandbox_used": True,
        "save_state_created": False,
        "write_memory_commands_sent": False,
        "cpu_register_mutations_sent": False,
        "controller_input_overrides_sent": False,
    },
}
Path(sys.argv[1]).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
PY
fi

if [ ! -s "$NAME_ENTRY_REPORT" ]; then
  python - "$NAME_ENTRY_REPORT" "$NAME_ENTRY_STATUS" <<'PY'
import json, sys
from pathlib import Path
report = {
    "schema_version": 1,
    "tool": "Mesen2-Diz",
    "probe": "Ruin Arm custom-name dispatcher and 65816 M/X state probe",
    "probe_status": sys.argv[2],
    "failure": "Name-entry dispatcher probe did not produce a report.",
    "safety": {
        "rom_modified": False,
        "wram_write_commands_sent": False,
        "cpu_register_mutations_sent": False,
        "sram_ipc_commands_sent": False,
        "persistent_sram_untouched": True,
        "save_state_commands_sent": False,
        "controller_input_overrides_sent": True,
        "all_controller_inputs_released": True,
    },
}
Path(sys.argv[1]).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
PY
fi

if [ ! -s "$TRACE_REPORT" ]; then
  python - "$TRACE_REPORT" "$TRACE_STATUS" <<'PY'
import json, sys
from pathlib import Path
report = {
    "schema_version": 1,
    "tool": "Mesen2-Diz",
    "probe_status": sys.argv[2],
    "failure": "Natural world-map flag trace did not produce a report.",
    "safety": {
        "rom_modified": False,
        "wram_write_commands_sent": False,
        "cpu_register_mutations_sent": False,
        "sram_ipc_commands_sent": False,
        "persistent_sram_untouched": True,
        "temporary_save_data_sandbox_used": True,
        "save_state_commands_sent": False,
        "controller_input_overrides_sent": False,
        "all_controller_inputs_released": True,
    },
}
Path(sys.argv[1]).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
PY
fi

if [ -n "$MESEN_PID" ]; then
  kill "$MESEN_PID" 2>/dev/null || true
fi

echo "Mesen2-Diz pilot status: $STATUS"
echo "Mesen2-Diz name-entry state probe status: $NAME_ENTRY_STATUS"
echo "Mesen2-Diz world-map flag trace status: $TRACE_STATUS"
if [ -n "$REASON" ]; then echo "Pilot note: $REASON"; fi
cat "$REPORT"
cat "$NAME_ENTRY_REPORT"
if [ "$STATUS" != "completed_read_only_smoke" ]; then
  echo "::error::Mesen2-Diz IPC smoke probe did not complete; refusing to mark DMA trace successful."
  exit 2
fi
if [ "$TRACE_STATUS" != "completed_natural_worldmap_flag_trace" ]; then
  echo "::error::Mesen2-Diz DMA/VRAM trace did not complete successfully."
  exit 3
fi
exit 0
