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
	static bool is_valid_size(const Size2i &p_size) {
		return RenderingDevice::_screen_is_valid_offscreen_size(p_size);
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
	CHECK(TestRenderingDeviceScreenAccess::is_valid_size(Size2i(1, 1)));
	CHECK(TestRenderingDeviceScreenAccess::is_valid_size(Size2i(640, 360)));
	CHECK_FALSE(TestRenderingDeviceScreenAccess::is_valid_size(Size2i(0, 360)));
	CHECK_FALSE(TestRenderingDeviceScreenAccess::is_valid_size(Size2i(640, 0)));

	CHECK(TestRenderingDeviceScreenAccess::format() == RenderingDevice::DATA_FORMAT_B8G8R8A8_UNORM);
	CHECK(TestRenderingDeviceScreenAccess::color_space() == RenderingDevice::COLOR_SPACE_REC709_NONLINEAR_SRGB);
	const BitField<RenderingDevice::TextureUsageBits> usage = TestRenderingDeviceScreenAccess::usage();
	CHECK(usage.has_flag(RenderingDevice::TEXTURE_USAGE_COLOR_ATTACHMENT_BIT));
	CHECK(usage.has_flag(RenderingDevice::TEXTURE_USAGE_CAN_COPY_FROM_BIT));
	CHECK_FALSE(usage.has_flag(RenderingDevice::TEXTURE_USAGE_SAMPLING_BIT));
	CHECK_FALSE(usage.has_flag(RenderingDevice::TEXTURE_USAGE_CAN_COPY_TO_BIT));
}

} // namespace TestRenderingDevice
