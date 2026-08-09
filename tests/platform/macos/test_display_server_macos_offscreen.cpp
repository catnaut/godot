/**************************************************************************/
/*  test_display_server_macos_offscreen.cpp                               */
/**************************************************************************/
/*                         This file is part of:                          */
/*                             GODOT ENGINE                               */
/*                        https://godotengine.org                         */
/**************************************************************************/
/* Copyright (c) 2014-present Godot Engine contributors (see AUTHORS.md). */
/* Copyright (c) 2007-2014 Juan Linietsky, Ariel Manzur.                  */
/*                                                                        */
/* Permission is hereby granted, free of charge, to any person obtaining  */
/* a copy of this software and associated documentation files (the        */
/* "Software"), to deal in the Software without restriction, including    */
/* without limitation the rights to use, copy, modify, merge, publish,    */
/* distribute, sublicense, and/or sell copies of the Software, and to     */
/* permit persons to whom the Software is furnished to do so, subject to  */
/* the following conditions:                                              */
/*                                                                        */
/* The above copyright notice and this permission notice shall be         */
/* included in all copies or substantial portions of the Software.        */
/*                                                                        */
/* THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,        */
/* EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF     */
/* MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. */
/* IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY   */
/* CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,   */
/* TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE      */
/* SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.                 */
/**************************************************************************/

#include "tests/test_macros.h"

TEST_FORCE_LINK(test_display_server_macos_offscreen)

#ifdef MACOS_ENABLED

#include "platform/macos/display_server_macos_offscreen.h"

struct TestDisplayServerMacOSOffscreenAccess {
	static Size2i sanitize_resolution(const Size2i &p_resolution) {
		return DisplayServerMacOSOffscreen::_sanitize_resolution(p_resolution);
	}

	static bool is_main_window(DisplayServerEnums::WindowID p_window) {
		return DisplayServerMacOSOffscreen::_is_main_window(p_window);
	}
};

namespace TestDisplayServerMacOSOffscreen {

TEST_CASE("[DisplayServer][macOS] Offscreen logical window invariants") {
	CHECK(TestDisplayServerMacOSOffscreenAccess::sanitize_resolution(Size2i(640, 360)) == Size2i(640, 360));
	CHECK(TestDisplayServerMacOSOffscreenAccess::sanitize_resolution(Size2i()) == Size2i(2, 2));
	CHECK(TestDisplayServerMacOSOffscreenAccess::is_main_window(DisplayServerEnums::MAIN_WINDOW_ID));
	CHECK_FALSE(TestDisplayServerMacOSOffscreenAccess::is_main_window(DisplayServerEnums::INVALID_WINDOW_ID));
}

TEST_CASE("[DisplayServer][macOS] Offscreen exposes only Metal") {
	const Vector<String> drivers = DisplayServerMacOSOffscreen::get_rendering_drivers_func();
#if defined(RD_ENABLED) && defined(METAL_ENABLED)
	REQUIRE(drivers.size() == 1);
	CHECK(drivers[0] == "metal");
#else
	CHECK(drivers.is_empty());
#endif
}

TEST_CASE("[DisplayServer][macOS] Offscreen registers only when its GPU backend is available") {
	const int initial_count = DisplayServer::get_create_function_count();
	REQUIRE(initial_count >= 1);

	DisplayServerMacOSOffscreen::register_offscreen_driver();

#if defined(RD_ENABLED) && defined(METAL_ENABLED)
	REQUIRE(DisplayServer::get_create_function_count() == initial_count + 1);
	CHECK(String(DisplayServer::get_create_function_name(initial_count - 1)) == "macos-offscreen");
	CHECK(String(DisplayServer::get_create_function_name(initial_count)) == "headless");
#else
	CHECK(DisplayServer::get_create_function_count() == initial_count);
#endif
}

TEST_CASE("[DisplayServer][macOS] Offscreen factory rejects incompatible requests before initialization") {
	Error error = OK;
	ERR_PRINT_OFF;
	DisplayServer *display_server = DisplayServerMacOSOffscreen::create_func("dummy", DisplayServerEnums::WINDOW_MODE_WINDOWED, DisplayServerEnums::VSYNC_DISABLED, 0, nullptr, Size2i(640, 360), DisplayServerEnums::SCREEN_PRIMARY, DisplayServerEnums::CONTEXT_ENGINE, 0, error);
	ERR_PRINT_ON;

	CHECK(display_server == nullptr);
	CHECK(error == ERR_INVALID_PARAMETER);

	error = OK;
	ERR_PRINT_OFF;
	display_server = DisplayServerMacOSOffscreen::create_func("metal", DisplayServerEnums::WINDOW_MODE_WINDOWED, DisplayServerEnums::VSYNC_DISABLED, 0, nullptr, Size2i(640, 360), DisplayServerEnums::SCREEN_PRIMARY, DisplayServerEnums::CONTEXT_EDITOR, 0, error);
	ERR_PRINT_ON;

	CHECK(display_server == nullptr);
	CHECK(error == ERR_UNAVAILABLE);

	error = OK;
	ERR_PRINT_OFF;
	display_server = DisplayServerMacOSOffscreen::create_func("metal", DisplayServerEnums::WINDOW_MODE_WINDOWED, DisplayServerEnums::VSYNC_DISABLED, 0, nullptr, Size2i(640, 360), DisplayServerEnums::SCREEN_PRIMARY, DisplayServerEnums::CONTEXT_ENGINE, 1, error);
	ERR_PRINT_ON;

	CHECK(display_server == nullptr);
	CHECK(error == ERR_INVALID_PARAMETER);

#if !defined(RD_ENABLED) || !defined(METAL_ENABLED)
	error = OK;
	ERR_PRINT_OFF;
	display_server = DisplayServerMacOSOffscreen::create_func("metal", DisplayServerEnums::WINDOW_MODE_WINDOWED, DisplayServerEnums::VSYNC_DISABLED, 0, nullptr, Size2i(640, 360), DisplayServerEnums::SCREEN_PRIMARY, DisplayServerEnums::CONTEXT_ENGINE, 0, error);
	ERR_PRINT_ON;

	CHECK(display_server == nullptr);
	CHECK(error == ERR_UNAVAILABLE);
#endif
}

} // namespace TestDisplayServerMacOSOffscreen

#endif // MACOS_ENABLED
