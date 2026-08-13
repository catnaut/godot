/**************************************************************************/
/*  test_rendering_device.cpp                                             */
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

#include "core/io/image.h"
#include "servers/rendering/rendering_device.h"
#include "tests/test_macros.h"

#if defined(MACOS_ENABLED) && defined(METAL_ENABLED)
#include "drivers/metal/rendering_context_driver_metal.h"
#endif

TEST_FORCE_LINK(test_rendering_device)

struct TestRenderingDeviceScreenAccess {
	static bool get_validated_byte_count(const Size2i &p_size, uint64_t p_max_width, uint64_t p_max_height, uint64_t &r_byte_count) {
		return RenderingDevice::_screen_get_validated_texture_byte_count(p_size, p_max_width, p_max_height, r_byte_count);
	}

	static RenderingDevice::DataFormat format() {
		return RenderingDevice::_screen_get_texture_format();
	}

	static RenderingDevice::ColorSpace color_space() {
		return RenderingDevice::_screen_get_texture_color_space();
	}

	static BitField<RenderingDevice::TextureUsageBits> usage() {
		return RenderingDevice::_screen_get_texture_usage();
	}

	static bool add_completed_texture_screen(LocalVector<DisplayServerEnums::WindowID> &r_completed_screens, DisplayServerEnums::WindowID p_screen) {
		return RenderingDevice::_screen_add_completed_texture_screen(r_completed_screens, p_screen);
	}

	static uint32_t remove_swap_chain_from_present_list(LocalVector<RenderingDeviceDriver::SwapChainID> &r_present_list, RenderingDeviceDriver::SwapChainID p_swap_chain) {
		return RenderingDevice::_screen_remove_swap_chain_from_present_list(r_present_list, p_swap_chain);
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

TEST_CASE("[RenderingDevice] Texture screen uses a bounded SDR readback contract") {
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
	CHECK(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(16'384, 16'384), 32'768, 32'768, byte_count));
	CHECK(byte_count == uint64_t(16'384) * 16'384 * 4);
	byte_count = 123;
	CHECK_FALSE(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(32'768, 32'768), 32'768, 32'768, byte_count));
	CHECK(byte_count == 123);
	CHECK_FALSE(TestRenderingDeviceScreenAccess::get_validated_byte_count(Size2i(INT32_MAX, INT32_MAX), INT32_MAX, INT32_MAX, byte_count));

	CHECK(TestRenderingDeviceScreenAccess::format() == RenderingDevice::DATA_FORMAT_B8G8R8A8_UNORM);
	CHECK(TestRenderingDeviceScreenAccess::color_space() == RenderingDevice::COLOR_SPACE_REC709_NONLINEAR_SRGB);
	const BitField<RenderingDevice::TextureUsageBits> usage = TestRenderingDeviceScreenAccess::usage();
	CHECK(usage.has_flag(RenderingDevice::TEXTURE_USAGE_COLOR_ATTACHMENT_BIT));
	CHECK(usage.has_flag(RenderingDevice::TEXTURE_USAGE_CAN_COPY_FROM_BIT));
	CHECK_FALSE(usage.has_flag(RenderingDevice::TEXTURE_USAGE_SAMPLING_BIT));
	CHECK_FALSE(usage.has_flag(RenderingDevice::TEXTURE_USAGE_CAN_COPY_TO_BIT));
}

TEST_CASE("[RenderingDevice] Completed texture screens are tracked once per frame") {
	LocalVector<DisplayServerEnums::WindowID> completed_screens;
	const DisplayServerEnums::WindowID first = 7;
	const DisplayServerEnums::WindowID second = 11;

	CHECK_FALSE(TestRenderingDeviceScreenAccess::add_completed_texture_screen(completed_screens, DisplayServerEnums::INVALID_WINDOW_ID));
	CHECK(TestRenderingDeviceScreenAccess::add_completed_texture_screen(completed_screens, first));
	CHECK_FALSE(TestRenderingDeviceScreenAccess::add_completed_texture_screen(completed_screens, first));
	CHECK(TestRenderingDeviceScreenAccess::add_completed_texture_screen(completed_screens, second));
	REQUIRE(completed_screens.size() == 2);
	CHECK(completed_screens[0] == first);
	CHECK(completed_screens[1] == second);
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

TEST_CASE("[RenderingDevice] Screen APIs reject the invalid window sentinel") {
	RenderingDevice rd;
	const DisplayServerEnums::WindowID invalid = DisplayServerEnums::INVALID_WINDOW_ID;

	ERR_PRINT_OFF;
	CHECK(rd.screen_create(invalid) == ERR_INVALID_PARAMETER);
	CHECK(rd.screen_create_offscreen(invalid, Size2i(1, 1)) == ERR_INVALID_PARAMETER);
	CHECK(rd.screen_resize(invalid, Size2i(1, 1)) == ERR_INVALID_PARAMETER);
	CHECK(rd.screen_prepare_for_drawing(invalid) == ERR_INVALID_PARAMETER);
	CHECK(rd.screen_get_width(invalid) == 0);
	CHECK(rd.screen_get_height(invalid) == 0);
	CHECK(rd.screen_get_pre_rotation_degrees(invalid) == 0);
	CHECK(rd.screen_get_framebuffer_format(invalid) == int64_t(RenderingDevice::INVALID_ID));
	CHECK(rd.screen_get_color_space(invalid) == RenderingDevice::COLOR_SPACE_MAX);
	CHECK_FALSE(rd.screen_get_hdr_output_supported(invalid));
	CHECK(rd.screen_get_hdr_output_reference_luminance(invalid) == 0.0f);
	CHECK(rd.screen_get_hdr_output_linear_luminance_scale(invalid) == 0.0f);
	CHECK(rd.screen_get_output_max_linear_value(invalid) == 0.0f);
	CHECK(rd.screen_get_output_image(invalid).is_null());
	CHECK(rd.screen_free(invalid) == ERR_INVALID_PARAMETER);
	CHECK(rd.draw_list_begin_for_screen(invalid) == int64_t(RenderingDevice::INVALID_ID));
	ERR_PRINT_ON;
}

#if defined(MACOS_ENABLED) && defined(METAL_ENABLED)
TEST_CASE_PENDING("[RenderingDevice][Metal] Texture screen lifecycle uses a real GPU") {
	RenderingContextDriverMetal context;
	REQUIRE(context.initialize() == OK);

	// The inner scope guarantees that RenderingDevice is finalized before its
	// stack-owned RenderingContextDriverMetal is destroyed.
	{
		RenderingDevice rd;
		REQUIRE(rd.initialize(&context) == OK);

		const DisplayServerEnums::WindowID screen = 41;
		const Size2i initial_size(4, 3);
		const Color clear_color(1.0f, 0.25f, 0.5f, 1.0f);
		CHECK(rd.screen_create_offscreen(screen, initial_size) == OK);
		ERR_PRINT_OFF;
		CHECK(rd.screen_create_offscreen(screen, initial_size) == ERR_CANT_CREATE);
		CHECK(rd.screen_create(screen) == ERR_CANT_CREATE);
		ERR_PRINT_ON;
		CHECK(rd.screen_get_width(screen) == initial_size.x);
		CHECK(rd.screen_get_height(screen) == initial_size.y);

		// Preparing is intentionally a no-op and must not make an output readable.
		CHECK(rd.screen_prepare_for_drawing(screen) == OK);
		ERR_PRINT_OFF;
		CHECK(rd.screen_get_output_image(screen).is_null());
		ERR_PRINT_ON;

		RenderingDevice::DrawListID draw_list = rd.draw_list_begin_for_screen(screen, clear_color);
		REQUIRE(draw_list != int64_t(RenderingDevice::INVALID_ID));
		rd.draw_list_end();
		// Ending the pass records work, but completion is only published on submit.
		ERR_PRINT_OFF;
		CHECK(rd.screen_get_output_image(screen).is_null());
		ERR_PRINT_ON;
		rd.submit();
		rd.sync();

		Ref<Image> image = rd.screen_get_output_image(screen);
		REQUIRE(image.is_valid());
		CHECK(image->get_size() == initial_size);
		CHECK(image->get_format() == Image::FORMAT_RGBA8);
		CHECK(image->get_pixel(0, 0).is_equal_approx(Color::from_rgba8(255, 64, 128)));

		// Invalid resize is rejected before allocation and preserves the old output.
		ERR_PRINT_OFF;
		CHECK(rd.screen_resize(screen, Size2i()) == ERR_INVALID_PARAMETER);
		ERR_PRINT_ON;
		CHECK(rd.screen_get_width(screen) == initial_size.x);
		CHECK(rd.screen_get_height(screen) == initial_size.y);
		CHECK(rd.screen_get_output_image(screen).is_valid());

		const Size2i resized(2, 5);
		CHECK(rd.screen_resize(screen, resized) == OK);
		CHECK(rd.screen_get_width(screen) == resized.x);
		CHECK(rd.screen_get_height(screen) == resized.y);
		ERR_PRINT_OFF;
		CHECK(rd.screen_get_output_image(screen).is_null());
		ERR_PRINT_ON;
		CHECK(rd.screen_free(screen) == OK);
		ERR_PRINT_OFF;
		CHECK(rd.screen_free(screen) == FAILED);
		ERR_PRINT_ON;
	}
}
#endif

} // namespace TestRenderingDevice
