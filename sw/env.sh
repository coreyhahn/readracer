# SPDX-License-Identifier: Apache-2.0
# Source me. One venv per host: the NFS tree is shared by hosts with
# different Python versions (desktop 3.13, labhost 3.12).
KM_CORE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export KM_CORE
export UV_PROJECT_ENVIRONMENT="$KM_CORE/.venv-$(hostname -s)"
UV="$(command -v uv || echo /snap/bin/uv)"
[ -x "$UV" ] || UV="$HOME/.local/bin/uv"
export UV
kmpy() { "$UV" run --project "$KM_CORE" --frozen python -I "$@"; }
