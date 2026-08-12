#!/bin/sh

set -eu

umask 077

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BUILD_DIR=${GODOT_WINDOW_PROBE_BUILD_DIR:-}
REMOVE_BUILD_DIR=0
LOCK_DIR=
LOCK_HELD=0

cleanup() {
	if [ "$LOCK_HELD" -eq 1 ]; then
		rmdir "$LOCK_DIR" 2>/dev/null || true
	fi
	if [ "$REMOVE_BUILD_DIR" -eq 1 ]; then
		rm -rf -- "$BUILD_DIR"
	fi
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

if [ -z "$BUILD_DIR" ]; then
	BUILD_DIR=$(mktemp -d "${TMPDIR:-/tmp}/godot-macos-window-probe.XXXXXX")
	REMOVE_BUILD_DIR=1
else
	case "$BUILD_DIR" in
		/*) ;;
		*)
			echo "GODOT_WINDOW_PROBE_BUILD_DIR must be absolute" >&2
			exit 2
			;;
	esac
	case "$BUILD_DIR" in
		/|/tmp|/private/tmp)
			echo "refusing unsafe probe build directory: $BUILD_DIR" >&2
			exit 2
			;;
	esac
	if [ -L "$BUILD_DIR" ]; then
		echo "probe build directory must not be a symbolic link: $BUILD_DIR" >&2
		exit 2
	fi
	if [ -e "$BUILD_DIR" ]; then
		if [ ! -d "$BUILD_DIR" ]; then
			echo "probe build path is not a directory: $BUILD_DIR" >&2
			exit 2
		fi
		if [ -n "$(find "$BUILD_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
			echo "probe build directory must be empty: $BUILD_DIR" >&2
			exit 2
		fi
	else
		mkdir -m 700 -p "$BUILD_DIR"
	fi
fi

LOCK_DIR=$BUILD_DIR/.godot-window-probe-build-lock
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
	echo "probe build directory is already in use: $BUILD_DIR" >&2
	exit 2
fi
LOCK_HELD=1

CLANG=$(xcrun --find clang++)
SDK_PATH=$(xcrun --sdk macosx --show-sdk-path)

"$CLANG" \
	-std=c++17 \
	-fobjc-arc \
	-isysroot "$SDK_PATH" \
	-dynamiclib \
	-Wall -Wextra -Werror -Wno-deprecated-declarations \
	-framework AppKit \
	-framework Foundation \
	"$SCRIPT_DIR/nswindow_probe.mm" \
	-o "$BUILD_DIR/libgodot_nswindow_probe.dylib"

"$CLANG" \
	-std=c++17 \
	-fobjc-arc \
	-isysroot "$SDK_PATH" \
	-Wall -Wextra -Werror -Wno-deprecated-declarations \
	-framework AppKit \
	-framework CoreGraphics \
	-framework Foundation \
	"$SCRIPT_DIR/cg_window_probe.mm" \
	-o "$BUILD_DIR/cg_window_probe"

echo "$BUILD_DIR"
