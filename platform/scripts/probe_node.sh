#!/bin/sh
# probe_node.sh - print host sandbox facts as JSON on a Linux node, without Python.
#
# Prints the same keys as `python -m rsi_harness.sandbox.probe`. Anything that
# could not be determined is null and its dotted key is listed in "unknown".
# Unknown is never turned into false or 0.
#
# STATUS: 需节点验证. First run on 2026-11-28 on GitHub-hosted runners (x86 and arm), where its
# output matched `rsi_harness.sandbox.probe` key for key. It reports whether /dev/kvm EXISTS, not
# whether the current user can open it; on the hosted x86 runner it exists but is not usable
# without sudo. Positive storage-snapshot detection (ZFS, btrfs, LVM thin) has never been seen.
#
# Usage:  sh probe_node.sh > inventory.json        (read-only; the only write is a temp clone test)
# Exit:   0 when JSON was printed.

# POSIX sh; no "local", so helper variables use a _pn_ prefix.
_pn_unknown=""
_pn_sep=""

_pn_add_unknown() {
  _pn_unknown="$_pn_unknown$_pn_sep\"$1\""
  _pn_sep=","
}

_pn_has() {
  command -v "$1" >/dev/null 2>&1
}

# Escape a string for JSON. Strips newlines, which do not belong in these values.
_pn_js() {
  printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | tr -d '\n\r\t'
}

# arch / kernel
if _pn_arch=$(uname -m 2>/dev/null) && [ -n "$_pn_arch" ]; then
  case "$_pn_arch" in
    amd64) _pn_arch=x86_64 ;;
    arm64) _pn_arch=aarch64 ;;
  esac
  _pn_arch_json="\"$(_pn_js "$_pn_arch")\""
else
  _pn_arch_json=null
  _pn_add_unknown arch
fi
if _pn_kernel=$(uname -r 2>/dev/null) && [ -n "$_pn_kernel" ]; then
  _pn_kernel_json="\"$(_pn_js "$_pn_kernel")\""
else
  _pn_kernel_json=null
  _pn_add_unknown kernel
fi

# os: PRETTY_NAME from /etc/os-release, else `uname -o`, else null.
_pn_os=""
if [ -r /etc/os-release ]; then
  _pn_pretty=$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release 2>/dev/null | head -n 1)
  _pn_pretty=${_pn_pretty#\"}
  _pn_pretty=${_pn_pretty%\"}
  _pn_os=$_pn_pretty
fi
if [ -z "$_pn_os" ]; then
  _pn_os=$(uname -o 2>/dev/null)
fi
if [ -n "$_pn_os" ]; then
  _pn_os_json="\"$(_pn_js "$_pn_os")\""
else
  _pn_os_json=null
  _pn_add_unknown os
fi

# kvm.present: false only when /dev exists and the node is definitely absent.
if [ -e /dev/kvm ]; then
  _pn_kvm=true
elif [ -d /dev ]; then
  _pn_kvm=false
else
  _pn_kvm=null
  _pn_add_unknown kvm.present
fi

# kvm.nested: Y/1 or N/0 in the vendor module parameter. No KVM means definitely unavailable.
_pn_nested=null
if [ "$_pn_kvm" = false ]; then
  _pn_nested=false
else
  for _pn_f in /sys/module/kvm_intel/parameters/nested /sys/module/kvm_amd/parameters/nested; do
    if [ -r "$_pn_f" ]; then
      _pn_v=$(cat "$_pn_f" 2>/dev/null | tr -d '[:space:]')
      case "$_pn_v" in
        Y | y | 1) _pn_nested=true ;;
        N | n | 0) _pn_nested=false ;;
      esac
    fi
  done
fi
case "$_pn_nested" in
  true | false) ;;
  *) _pn_add_unknown kvm.nested ;;
esac

# memory_available_bytes: MemAvailable from /proc/meminfo (kB), else null.
_pn_mem=$(awk '/^MemAvailable:/{print $2 * 1024; found=1; exit} END{exit !found}' /proc/meminfo 2>/dev/null)
if [ -n "$_pn_mem" ]; then
  _pn_mem_json=$_pn_mem
else
  _pn_mem_json=null
  _pn_add_unknown memory_available_bytes
fi

# cpu_cores
_pn_cores=$(getconf _NPROCESSORS_ONLN 2>/dev/null)
case "$_pn_cores" in
  '' | *[!0-9]* | 0)
    _pn_cores_json=null
    _pn_add_unknown cpu_cores
    ;;
  *) _pn_cores_json=$_pn_cores ;;
esac

# filesystem_snapshot.reflink: clone a real file; never falls back to a plain copy.
_pn_reflink=null
if _pn_has cp && _pn_tmp=$(mktemp -d 2>/dev/null); then
  echo x > "$_pn_tmp/a" 2>/dev/null
  if cp --reflink=always "$_pn_tmp/a" "$_pn_tmp/b" 2>"$_pn_tmp/err"; then
    _pn_reflink=true
  else
    # An unrecognised option means this cp cannot be asked; it says nothing about the filesystem.
    if grep -qiE 'illegal option|unrecognized option|invalid option' "$_pn_tmp/err" 2>/dev/null; then
      _pn_reflink=null
    else
      _pn_reflink=false
    fi
  fi
  rm -rf "$_pn_tmp"
fi
case "$_pn_reflink" in
  true | false) ;;
  *) _pn_add_unknown filesystem_snapshot.reflink ;;
esac

# filesystem_snapshot.zfs: tool absent -> false; tool errors -> null; else "any dataset".
if ! _pn_has zfs; then
  _pn_zfs=false
else
  _pn_out=$(zfs list -H -t filesystem -o name 2>/dev/null)
  _pn_rc=$?
  if [ "$_pn_rc" -eq 0 ]; then
    if [ -n "$_pn_out" ]; then _pn_zfs=true; else _pn_zfs=false; fi
  else
    _pn_zfs=null
  fi
fi
case "$_pn_zfs" in
  true | false) ;;
  *) _pn_add_unknown filesystem_snapshot.zfs ;;
esac

# filesystem_snapshot.btrfs: does the kernel list btrfs?
if [ -r /proc/filesystems ]; then
  if awk '$1 == "btrfs" { found = 1 } END { exit !found }' /proc/filesystems 2>/dev/null; then
    _pn_btrfs=true
  else
    _pn_btrfs=false
  fi
else
  _pn_btrfs=null
fi
case "$_pn_btrfs" in
  true | false) ;;
  *) _pn_add_unknown filesystem_snapshot.btrfs ;;
esac

# filesystem_snapshot.lvm_thin: any LV whose attributes start with "tw" (thin pool, writable).
if ! _pn_has lvs; then
  _pn_thin=false
else
  _pn_out=$(lvs --noheadings -o lv_attr 2>/dev/null)
  _pn_rc=$?
  if [ "$_pn_rc" -eq 0 ]; then
    if printf '%s\n' "$_pn_out" | awk 'substr($1, 1, 2) == "tw" { found = 1 } END { exit !found }'; then
      _pn_thin=true
    else
      _pn_thin=false
    fi
  else
    _pn_thin=null
  fi
fi
case "$_pn_thin" in
  true | false) ;;
  *) _pn_add_unknown filesystem_snapshot.lvm_thin ;;
esac

# docker / firecracker: absent binary -> false; present but not working -> false; cannot tell -> null.
_pn_tool() {
  # $1 = binary, $2... = command that must succeed
  if ! _pn_has "$1"; then
    printf false
    return
  fi
  shift
  if "$@" >/dev/null 2>&1; then
    printf true
  else
    printf false
  fi
}
_pn_docker=$(_pn_tool docker docker info)
_pn_fc=$(_pn_tool firecracker firecracker --version)
case "$_pn_docker" in
  true | false) ;;
  *) _pn_add_unknown docker ;;
esac
case "$_pn_fc" in
  true | false) ;;
  *) _pn_add_unknown firecracker ;;
esac

printf '{\n'
printf '  "arch": %s,\n' "$_pn_arch_json"
printf '  "kernel": %s,\n' "$_pn_kernel_json"
printf '  "os": %s,\n' "$_pn_os_json"
printf '  "kvm": { "present": %s, "nested": %s },\n' "$_pn_kvm" "$_pn_nested"
printf '  "memory_available_bytes": %s,\n' "$_pn_mem_json"
printf '  "cpu_cores": %s,\n' "$_pn_cores_json"
printf '  "filesystem_snapshot": { "reflink": %s, "zfs": %s, "btrfs": %s, "lvm_thin": %s },\n' \
  "$_pn_reflink" "$_pn_zfs" "$_pn_btrfs" "$_pn_thin"
printf '  "docker": %s,\n' "$_pn_docker"
printf '  "firecracker": %s,\n' "$_pn_fc"
printf '  "unknown": [%s]\n' "$_pn_unknown"
printf '}\n'
