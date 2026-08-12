/**************************************************************************/
/*  test_rendering_device.cpp                                             */
/**************************************************************************/
/*                         This file is part of:                          */
/*                             GODOT ENGINE                               */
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

#include "servers/rendering/rendering_device.h"
#include "tests/test_macros.h"

TEST_FORCE_LINK(test_rendering_device)

struct TestRenderingDeviceScreenAccess {
	static bool get_validated_byte_count(const Size2i &p_size, uint64_t p_max_width, uint64_t p_max_height, uint64_t &r_byte_count) {
		return RenderingDevice::_screen_get_validated_offscreen_byte_count(p_size, p_max_width, p_max_height, r_byte_count);
	}

	static RenderingDevice::DataFormat format() {
		return RenderingDevice::_screen_get_offscreen_format();
	}

	static RenderingDevice::ColorSpace color_space() {
		return RenderingDevice::_screen_get_offscreen_color_space();
	}

	static BitField<RenderingDevice::TextureUsageBits> usage() {
		return RenderingDevice::_screen_get_offscreen_texture_usage();
	}

	static bool is_valid_offscreen_id(DisplayServerEnums::WindowID p_screen) {
		return RenderingDevice::_screen_is_valid_offscreen_id(p_screen);
	}

	static uint32_t remove_swap_chain_from_present_list(LocalVector<RenderingDeviceDriver::SwapChainID> &r_present_list, RenderingDeviceDriver::SwapChainID p_swap_chain) {
		return RenderingDevice::_screen_remove_swap_chain_from_present_list(r_present_list, p_swap_chain);
	}

	static bool add_completed_offscreen_screen(LocalVector<DisplayServerEnums::WindowID> &r_completed_screens, DisplayServerEnums::WindowID p_screen) {
		return RenderingDevice::_screen_add_completed_offscreen_screen(r_completed_screens, p_screen);
	}
};

namespace TestRenderingDevice {

TEST_CASE("[RenderingDevice] Initialization options keep local defaults") {
	const RenderingDevice::InitializationOptions options;

	CHECK(options.device_role == RenderingDevice::InitializationOptions::DeviceRole::LOCAL);
	CHECK(options.present_window == DisplayServerEnums::INVALID_WINDOW_ID);
}

TEST_CASE("[RenderingDevice] Main role does not require a present surface") {
	const RenderingDevice::InitializationOptions options = RenderingDevice::InitializationOptions::make_main_device();

	CHECK(options.device_role == RenderingDevice::InitializationOptions::DeviceRole::MAIN);
	CHECK(options.present_window == DisplayServerEnums::INVALID_WINDOW_ID);

	const RenderingDevice::InitializationOptions windowed_options = RenderingDevice::InitializationOptions::make_main_device(DisplayServerEnums::MAIN_WINDOW_ID);
	CHECK(windowed_options.device_role == RenderingDevice::InitializationOptions::DeviceRole::MAIN);
	CHECK(windowed_options.present_window == DisplayServerEnums::MAIN_WINDOW_ID);
}

TEST_CASE("[RenderingDevice] Texture-backed screen uses the native SDR output contract") {
	uint64_t byte_count = 0;
	CHECK(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(1, 1), 16'384, 16'384, byte_count));
	CHECK(byte_count == 4);
	CHECK(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(640, 360), 16'384, 16'384, byte_count));
	CHECK(byte_count == 640 * 360 * 4);
	CHECK_FALSE(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(0, 360), 16'384, 16'384, byte_count));
	CHECK_FALSE(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(640, 0), 16'384, 16'384, byte_count));
	CHECK_FALSE(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(-1, 360), 16'384, 16'384, byte_count));

	CHECK(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(4'096, 2'048), 4'096, 2'048, byte_count));
	CHECK(byte_count == uint64_t(4'096) * 2'048 * 4);
	byte_count = 123;
	CHECK_FALSE(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(4'097, 2'048), 4'096, 2'048, byte_count));
	CHECK(byte_count == 123);
	CHECK_FALSE(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(4'096, 2'049), 4'096, 2'048, byte_count));

	// Metal's maximum 2D texture dimensions remain representable by the uint32_t
	// byte sizes used by RenderingDevice texture copy and readback paths.
	CHECK(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(16'384, 16'384), 16'384, 16'384, byte_count));
	CHECK(byte_count == uint64_t(16'384) * 16'384 * 4);

	// Although each component fits Size2i, this BGRA8 image is one byte-count
	// unit beyond what RenderingDevice's texture readback path can represent.
	byte_count = 456;
	CHECK_FALSE(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(32'768, 32'768), 32'768, 32'768, byte_count));
	CHECK(byte_count == 456);
	CHECK_FALSE(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(INT32_MAX, INT32_MAX), INT32_MAX, INT32_MAX, byte_count));

	CHECK(TestRenderingDeviceScreenAccess::format() == RenderingDevice::DATA_FORMAT_B8G8R8A8_UNORM);
	CHECK(TestRenderingDeviceScreenAccess::color_space() == RenderingDevice::COLOR_SPACE_REC709_NONLINEAR_SRGB);
	const BitField<RenderingDevice::TextureUsageBits> usage = TestRenderingDeviceScreenAccess::usage();
	CHECK(usage.has_flag(RenderingDevice::TEXTURE_USAGE_COLOR_ATTACHMENT_BIT));
	CHECK(usage.has_flag(RenderingDevice::TEXTURE_USAGE_CAN_COPY_FROM_BIT));
	CHECK_FALSE(usage.has_flag(RenderingDevice::TEXTURE_USAGE_SAMPLING_BIT));
	CHECK_FALSE(usage.has_flag(RenderingDevice::TEXTURE_USAGE_CAN_COPY_TO_BIT));
}

TEST_CASE("[RenderingDevice] Completed offscreen screens are tracked once per frame") {
	LocalVector<DisplayServerEnums::WindowID> completed_screens;
	const DisplayServerEnums::WindowID first = 7;
	const DisplayServerEnums::WindowID second = 11;

	CHECK_FALSE(TestRenderingDeviceScreenAccess::add_completed_offscreen_screen(completed_screens, DisplayServerEnums::INVALID_WINDOW_ID));
	CHECK(TestRenderingDeviceScreenAccess::add_completed_offscreen_screen(completed_screens, first));
	CHECK_FALSE(TestRenderingDeviceScreenAccess::add_completed_offscreen_screen(completed_screens, first));
	CHECK(TestRenderingDeviceScreenAccess::add_completed_offscreen_screen(completed_screens, second));
	REQUIRE(completed_screens.size() == 2);
	CHECK(completed_screens[0] == first);
	CHECK(completed_screens[1] == second);
}

TEST_CASE("[RenderingDevice] Offscreen screens require a usable screen ID") {
	CHECK_FALSE(TestRenderingDeviceScreenAccess::is_valid_offscreen_id(DisplayServerEnums::INVALID_WINDOW_ID));
	CHECK(TestRenderingDeviceScreenAccess::is_valid_offscreen_id(DisplayServerEnums::MAIN_WINDOW_ID));
	CHECK(TestRenderingDeviceScreenAccess::is_valid_offscreen_id(7));
}

TEST_CASE("[RenderingDevice] Freeing a screen removes every pending presentation") {
	const RenderingDeviceDriver::SwapChainID released(11);
	const RenderingDeviceDriver::SwapChainID retained_a(22);
	const RenderingDeviceDriver::SwapChainID retained_b(33);
	LocalVector<RenderingDeviceDriver::SwapChainID> pending = { released, retained_a, released, retained_b, released };

	CHECK(TestRenderingDeviceScreenAccess::remove_swap_chain_from_present_list(pending, released) == 3);
	REQUIRE(pending.size() == 2);
	CHECK(pending[0] == retained_a);
	CHECK(pending[1] == retained_b);
	CHECK(TestRenderingDeviceScreenAccess::remove_swap_chain_from_present_list(pending, released) == 0);
}

} // namespace TestRenderingDevice
