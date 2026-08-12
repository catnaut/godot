/**************************************************************************/
/*  display_server_macos_offscreen.cpp                                    */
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

#include "display_server_macos_offscreen.h"

#if defined(RD_ENABLED)
#include "servers/rendering/renderer_rd/renderer_compositor_rd.h"
#include "servers/rendering/rendering_device.h"
#include "servers/rendering/rendering_server.h"
#if defined(METAL_ENABLED)
#include "drivers/metal/metal_runtime_diagnostics.h"
#include "drivers/metal/rendering_context_driver_metal.h"
#if defined(THREADS_ENABLED)
#include "platform/macos/gpu_offscreen_startup_gate_macos.h"
#endif
#endif
#endif

Size2i DisplayServerMacOSOffscreen::_sanitize_resolution(const Size2i &p_resolution) {
	return Size2i(MAX(p_resolution.x, MIN_LOGICAL_DIMENSION), MAX(p_resolution.y, MIN_LOGICAL_DIMENSION));
}

bool DisplayServerMacOSOffscreen::_is_main_window(DisplayServerEnums::WindowID p_window) {
	return p_window == DisplayServerEnums::MAIN_WINDOW_ID;
}

Error DisplayServerMacOSOffscreen::_initialize_rendering(const String &p_rendering_driver) {
#if !defined(RD_ENABLED) || !defined(METAL_ENABLED)
	return ERR_UNAVAILABLE;
#else
	ERR_FAIL_COND_V(p_rendering_driver != "metal", ERR_INVALID_PARAMETER);

	RenderingContextDriverMetal *metal_rendering_context = memnew(RenderingContextDriverMetal);
#if defined(THREADS_ENABLED)
	metal_rendering_context->set_shader_compile_startup_wave(MacOSGPUOffscreenStartupGate::get_active_wave());
#endif
	rendering_context = metal_rendering_context;
	Error err = rendering_context->initialize();
	if (err != OK) {
		ERR_PRINT("Could not initialize the Metal rendering context for macOS GPU offscreen mode.");
		_finalize_rendering();
		return err;
	}

	rendering_device = memnew(RenderingDevice);
	const RenderingDevice::InitializationOptions options = RenderingDevice::InitializationOptions::make_main_device();
	err = rendering_device->initialize(rendering_context, options);
	if (err != OK) {
		ERR_PRINT("Could not initialize the surface-less main RenderingDevice for macOS GPU offscreen mode.");
		_finalize_rendering();
		return err;
	}

	err = rendering_device->screen_create_offscreen(DisplayServerEnums::MAIN_WINDOW_ID, logical_size);
	if (err != OK) {
		ERR_PRINT("Could not create the texture-backed logical screen for macOS GPU offscreen mode.");
		_finalize_rendering();
		return err;
	}
	MetalRuntimeDiagnostics::set_offscreen_screen_texture_logical_bytes(
			static_cast<uint64_t>(logical_size.x) * static_cast<uint64_t>(logical_size.y) * 4);

	// RenderingServerDefault constructs and initializes the compositor after the
	// DisplayServer factory returns, exactly as in normal Metal mode.
	RendererCompositorRD::make_current();
	print_verbose(vformat("macOS GPU offscreen renderer: %s device '%s', %d queued frames, %dx%d texture-backed output, no native surface.", rendering_device->get_device_api_name(), rendering_device->get_device_name(), rendering_device->get_frame_delay(), logical_size.x, logical_size.y));
	return OK;
#endif
}

void DisplayServerMacOSOffscreen::_finalize_rendering() {
#if defined(RD_ENABLED)
#if defined(METAL_ENABLED)
	MetalRuntimeDiagnostics::set_offscreen_screen_texture_logical_bytes(0);
#endif
	// The device owns backend resources created from the context, so it must be
	// destroyed first on both normal shutdown and partial initialization.
	if (rendering_device) {
		memdelete(rendering_device);
		rendering_device = nullptr;
	}

	if (rendering_context) {
		memdelete(rendering_context);
		rendering_context = nullptr;
	}
#endif
}

DisplayServerMacOSOffscreen::DisplayServerMacOSOffscreen(const Size2i &p_resolution) :
		logical_size(_sanitize_resolution(p_resolution)) {
}

DisplayServerMacOSOffscreen::~DisplayServerMacOSOffscreen() {
	_finalize_rendering();
}

DisplayServer *DisplayServerMacOSOffscreen::create_func(const String &p_rendering_driver, DisplayServerEnums::WindowMode p_mode, DisplayServerEnums::VSyncMode p_vsync_mode, uint32_t p_flags, const Vector2i *p_position, const Vector2i &p_resolution, int p_screen, DisplayServerEnums::Context p_context, int64_t p_parent_window, Error &r_error) {
	r_error = OK;

	if (p_rendering_driver != "metal") {
		r_error = ERR_INVALID_PARAMETER;
		ERR_PRINT(vformat("The macos-offscreen display server requires the Metal rendering driver, got '%s'.", p_rendering_driver));
		return nullptr;
	}

	if (p_context != DisplayServerEnums::CONTEXT_ENGINE) {
		r_error = ERR_UNAVAILABLE;
		ERR_PRINT("The macos-offscreen display server currently supports ordinary project execution only.");
		return nullptr;
	}

	if (p_parent_window != 0) {
		r_error = ERR_INVALID_PARAMETER;
		ERR_PRINT("The macos-offscreen display server cannot be embedded in a native parent window.");
		return nullptr;
	}

#if !defined(RD_ENABLED) || !defined(METAL_ENABLED)
	r_error = ERR_UNAVAILABLE;
	ERR_PRINT("The macos-offscreen display server requires a build with RenderingDevice and Metal support.");
	return nullptr;
#else
	DisplayServerMacOSOffscreen *display_server = memnew(DisplayServerMacOSOffscreen(p_resolution));
	r_error = display_server->_initialize_rendering(p_rendering_driver);
	if (r_error != OK) {
		ERR_PRINT("The macos-offscreen display server could not initialize its surface-less Metal renderer.");
		memdelete(display_server);
		return nullptr;
	}
	return display_server;
#endif
}

Vector<String> DisplayServerMacOSOffscreen::get_rendering_drivers_func() {
	Vector<String> drivers;
#if defined(RD_ENABLED) && defined(METAL_ENABLED)
	drivers.push_back("metal");
#endif
	return drivers;
}

bool DisplayServerMacOSOffscreen::is_available() {
#if defined(RD_ENABLED) && defined(METAL_ENABLED)
	return true;
#else
	return false;
#endif
}

void DisplayServerMacOSOffscreen::register_offscreen_driver() {
	if (is_available()) {
		register_create_function("macos-offscreen", create_func, get_rendering_drivers_func);
	}
}

Point2i DisplayServerMacOSOffscreen::screen_get_position(int p_screen) const {
	return Point2i();
}

Size2i DisplayServerMacOSOffscreen::screen_get_size(int p_screen) const {
	return logical_size;
}

Rect2i DisplayServerMacOSOffscreen::screen_get_usable_rect(int p_screen) const {
	return Rect2i(Point2i(), logical_size);
}

int DisplayServerMacOSOffscreen::screen_get_dpi(int p_screen) const {
	return LOGICAL_DPI;
}

Ref<Image> DisplayServerMacOSOffscreen::screen_get_image(int p_screen) const {
	if (p_screen != DisplayServerEnums::SCREEN_OF_MAIN_WINDOW && p_screen != DisplayServerEnums::SCREEN_PRIMARY && p_screen != 0) {
		return Ref<Image>();
	}

#if !defined(RD_ENABLED) || !defined(METAL_ENABLED)
	return Ref<Image>();
#else
	RenderingServer *rendering_server = RenderingServer::get_singleton();
	if (rendering_server == nullptr) {
		return Ref<Image>();
	}
	return rendering_server->screen_get_output_image(DisplayServerEnums::MAIN_WINDOW_ID);
#endif
}

Vector<DisplayServerEnums::WindowID> DisplayServerMacOSOffscreen::get_window_list() const {
	Vector<DisplayServerEnums::WindowID> windows;
	windows.push_back(DisplayServerEnums::MAIN_WINDOW_ID);
	return windows;
}

DisplayServerEnums::WindowID DisplayServerMacOSOffscreen::get_window_at_screen_position(const Point2i &p_position) const {
	return Rect2i(Point2i(), logical_size).has_point(p_position) ? DisplayServerEnums::MAIN_WINDOW_ID : DisplayServerEnums::INVALID_WINDOW_ID;
}

void DisplayServerMacOSOffscreen::window_attach_instance_id(ObjectID p_instance, DisplayServerEnums::WindowID p_window) {
	if (_is_main_window(p_window)) {
		attached_instance_id = p_instance;
	}
}

ObjectID DisplayServerMacOSOffscreen::window_get_attached_instance_id(DisplayServerEnums::WindowID p_window) const {
	return _is_main_window(p_window) ? attached_instance_id : ObjectID();
}

void DisplayServerMacOSOffscreen::window_set_rect_changed_callback(const Callable &p_callable, DisplayServerEnums::WindowID p_window) {
	if (_is_main_window(p_window)) {
		rect_changed_callback = p_callable;
	}
}

int DisplayServerMacOSOffscreen::window_get_current_screen(DisplayServerEnums::WindowID p_window) const {
	return _is_main_window(p_window) ? 0 : DisplayServerEnums::INVALID_SCREEN;
}

void DisplayServerMacOSOffscreen::window_set_size(const Size2i p_size, DisplayServerEnums::WindowID p_window) {
	if (!_is_main_window(p_window)) {
		return;
	}

	const Size2i new_size = _sanitize_resolution(p_size);
	if (logical_size == new_size) {
		return;
	}

#if defined(RD_ENABLED)
	Error err = ERR_UNAVAILABLE;
	RenderingServer *rendering_server = RenderingServer::get_singleton();
	if (rendering_server != nullptr) {
		err = rendering_server->screen_resize(DisplayServerEnums::MAIN_WINDOW_ID, new_size);
	} else if (rendering_device != nullptr) {
		// During early startup the RenderingDevice and caller share the render
		// thread, before RenderingServerDefault exists to marshal the operation.
		err = rendering_device->screen_resize(DisplayServerEnums::MAIN_WINDOW_ID, new_size);
	}
	if (err != OK) {
		ERR_PRINT(vformat("Could not resize the macOS GPU offscreen output to %dx%d.", new_size.x, new_size.y));
		return;
	}
#endif

	logical_size = new_size;
#if defined(METAL_ENABLED)
	MetalRuntimeDiagnostics::set_offscreen_screen_texture_logical_bytes(
			static_cast<uint64_t>(logical_size.x) * static_cast<uint64_t>(logical_size.y) * 4);
#endif
	if (rect_changed_callback.is_valid()) {
		rect_changed_callback.call(Rect2i(Point2i(), logical_size));
	}
}

Size2i DisplayServerMacOSOffscreen::window_get_size(DisplayServerEnums::WindowID p_window) const {
	return _is_main_window(p_window) ? logical_size : Size2i();
}
