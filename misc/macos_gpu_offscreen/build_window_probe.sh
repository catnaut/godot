#!/bin/sh

set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BUILD_DIR=${GODOT_WINDOW_PROBE_BUILD_DIR:-${TMPDIR:-/tmp}/godot-macos-window-probe}
CLANG=$(xcrun --find clang++)
SDK_PATH=$(xcrun --sdk macosx --show-sdk-path)

mkdir -p "$BUILD_DIR"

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
