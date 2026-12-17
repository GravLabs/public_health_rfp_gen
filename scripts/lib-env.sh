# Shared azd environment accessors. Source this file; do not execute it.
#
#   source "$(dirname "${BASH_SOURCE[0]}")/lib-env.sh"
#
# Why this exists: azd 1.30's `azd env get-value KEY` prints the error text
# for an UNSET key on STDOUT and exits non-zero. The obvious
#
#   V=$(azd env get-value KEY 2>/dev/null || echo default)
#
# therefore yields "error text\ndefault" for unset keys, and every
# [ -n "$V" ] "is it set?" test comes out true — scripts then run with
# garbage values (error text as a resource-group name, a bogus site ID into
# the Fabric step, error text written into .env). These helpers only ever
# echo a value when azd exited zero, so an unset key cleanly yields the
# default (or nothing).

# get_env KEY [DEFAULT]
# Echo the azd env value for KEY, or DEFAULT (empty when omitted) when the
# key is unset. Never fails.
get_env() {
  local key="$1" default="${2-}" v
  if v=$(azd env get-value "$key" 2>/dev/null); then
    printf '%s\n' "$v"
  else
    printf '%s\n' "$default"
  fi
}

# require_env KEY
# Like get_env, but for values a step cannot proceed without: on success
# echoes the value; when the key is unset or empty, prints a clear error to
# stderr and returns 1 so the caller can mark the run failed instead of
# continuing with a missing or garbage value.
require_env() {
  local key="$1" v
  if v=$(azd env get-value "$key" 2>/dev/null) && [ -n "$v" ]; then
    printf '%s\n' "$v"
  else
    echo "ERROR: azd env value '$key' is not set — set it with 'azd env set $key <value>' (or run the install phase that produces it) and re-run." >&2
    return 1
  fi
}