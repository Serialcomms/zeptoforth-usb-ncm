#!/bin/sh
# Run every check. Must be run from the top of the tree, since the two
# checks that read the Forth sources locate them by relative path.
#
#   checks/run_all.sh
#
# Exits non-zero if any check fails.

set -e

if [ ! -d src/rp_common/forth ]; then
  echo "run from the top of the tree" >&2
  exit 2
fi

status=0

for check in \
  checks/check_forth_order.py \
  checks/check_compile_state.py \
  checks/check_descriptors.py \
  checks/check_ntb.py \
  checks/check_double_buffer.py \
  checks/check_double_buffer_tx.py \
  checks/check_interface_logic.py \
  checks/check_lfn.py
do
  echo "--- $check"
  if ! python3 -I "$check"; then
    status=1
  fi
done

exit $status
