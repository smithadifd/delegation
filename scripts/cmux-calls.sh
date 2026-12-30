# shellcheck shell=bash
# The cmux 0.65 calls the seat scripts make, one named function per call.
# Sourced by launch-seat.sh and safe-send.sh; never run on its own.
# cmux_calls.py is the same list for Python callers: a call both languages make
# has the same name and the same argument list in both files.
#
# Each function takes the cmux program and the values of its call, and puts the
# whole argument list in the array cmux_call. It runs nothing: the caller runs
# "${cmux_call[@]}", prints it, or hands it to a bounded runner, and reads the
# result itself. Callers reach these functions only through their own cmux_build,
# which empties cmux_call first and stops the caller when a function is missing,
# fails or leaves no list. The next build overwrites cmux_call, so a caller that
# needs a list later copies it first.

cmux_call_workspace_list() { # <cmux>
  cmux_call=("$1" workspace list)
}

# The listings with ids name every item by its UUID as well as its short ref.
cmux_call_workspace_list_with_ids() { # <cmux>
  cmux_call=("$1" --id-format both workspace list)
}

cmux_call_surface_list() { # <cmux> <workspace>
  cmux_call=("$1" list-pane-surfaces --workspace "$2")
}

cmux_call_surface_list_with_ids() { # <cmux> <workspace>
  cmux_call=("$1" --id-format both list-pane-surfaces --workspace "$2")
}

cmux_call_new_workspace() { # <cmux> <name> <cwd> <NAME=value> <NAME=value>
  cmux_call=("$1" new-workspace --name "$2" --cwd "$3" --focus false
    --env "$4" --env "$5")
}

# Types text and presses nothing. The target kind is workspace or surface.
cmux_call_send_text() { # <cmux> <workspace|surface> <target> <text>
  cmux_call=("$1" send "--$2" "$3" -- "$4")
}

# The key is passed as written; callers use enter, return and Enter.
cmux_call_send_key() { # <cmux> <workspace|surface> <target> <key>
  cmux_call=("$1" send-key "--$2" "$3" "$4")
}

cmux_call_close_workspace() { # <cmux> <workspace>
  cmux_call=("$1" close-workspace --workspace "$2")
}

cmux_call_close_workspace_force() { # <cmux> <workspace>
  cmux_call=("$1" close-workspace --workspace "$2" --force)
}

cmux_call_close_surface() { # <cmux> <surface>
  cmux_call=("$1" close-surface --surface "$2")
}

cmux_call_close_surface_force() { # <cmux> <surface>
  cmux_call=("$1" close-surface --surface "$2" --force)
}

# Keep this last: a caller checks for it to know that the whole file was read.
cmux_calls_complete() { :; }
