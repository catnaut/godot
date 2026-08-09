/**************************************************************************/
/*  metal_pre_present_capture.h                                           */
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

#pragma once

#if defined(DEV_ENABLED) && defined(MACOS_ENABLED) && defined(METAL_ENABLED)

#include "core/string/ustring.h"

#include <Metal/Metal.hpp>

#include <memory>

namespace MTL3 {
class MDCommandBuffer;
}

// Opt-in integration-test hook for capturing a normal window's drawable after
// the final compositor pass. This is deliberately not part of RenderingDevice's
// public API and is compiled out of non-DEV builds.
class MetalPrePresentCapture {
	struct State;
	std::shared_ptr<State> state;

	explicit MetalPrePresentCapture(std::shared_ptr<State> p_state);

public:
	struct SurfaceMetadata {
		bool hdr_enabled = false;
		float hdr_reference_luminance = 200.0f;
		float hdr_linear_luminance_scale = 200.0f;
		float hdr_max_luminance = 1000.0f;
	};

	static std::shared_ptr<MetalPrePresentCapture> create_from_environment(MTL::Device *p_device);

	void capture(MTL3::MDCommandBuffer *p_command_buffer, MTL::Texture *p_texture, const SurfaceMetadata &p_metadata);
	void shutdown();

	~MetalPrePresentCapture();
};

#endif // DEV_ENABLED && MACOS_ENABLED && METAL_ENABLED
