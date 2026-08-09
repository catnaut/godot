/**************************************************************************/
/*  metal_runtime_diagnostics.h                                           */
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

#pragma once

#include <cstddef>
#include <cstdint>

// Opt-in process diagnostics for proving that a Metal run did (or did not)
// enter native Surface, drawable, and presentation paths. The counters are
// intentionally independent of the GPU offscreen mode: they observe actual
// calls and never infer that a run is offscreen.
class MetalRuntimeDiagnostics {
public:
	static constexpr const char *ENVIRONMENT_VARIABLE = "GODOT_MTL_DIAGNOSTICS";
	static constexpr const char *SCHEMA = "godot_metal_runtime_diagnostics_v1";

	enum Counter : uint32_t {
		METAL_CONTEXT_INITIALIZE_CALLS,
		METAL_CONTEXT_INITIALIZE_SUCCESSES,
		METAL_CONTEXT_INITIALIZE_FAILURES,
		RENDERING_CONTEXT_WINDOW_CREATE_CALLS,
		METAL_SURFACE_CREATE_CALLS,
		METAL_LAYER_BACKED_SURFACE_CREATE_CALLS,
		METAL_SURFACE_LAYER_CREATE_CALLS,
		METAL_LEGACY_OFFSCREEN_SURFACE_CREATE_CALLS,
		METAL_SWAP_CHAIN_CREATE_CALLS,
		METAL_SWAP_CHAIN_ACQUIRE_FRAMEBUFFER_CALLS,
		METAL_LAYER_NEXT_DRAWABLE_CALLS,
		METAL_LAYER_NEXT_DRAWABLE_SUCCESSES,
		METAL_SURFACE_PRESENT_CALLS,
		METAL_SURFACE_NEXT_DRAWABLE_CALLS,
		METAL_SURFACE_NEXT_DRAWABLE_SUCCESSES,
		METAL_PRESENT_REQUESTS_ENQUEUED,
		METAL_PRESENT_API_CALLS,
		METAL_COMMAND_BUFFER_PRESENT_DRAWABLE_CALLS,
		METAL_DRAWABLE_PRESENT_CALLS,
		METAL_DRAWABLE_PRESENTED_CALLBACKS,
		METAL_COMMAND_QUEUE_EXECUTE_CALLS_TOTAL,
		METAL_COMMAND_QUEUE_EXECUTE_AND_PRESENT_CALLS,
		METAL_COMMAND_QUEUE_EXECUTE_AND_PRESENT_SWAP_CHAIN_ARGUMENTS,
		COUNTER_MAX,
	};

	struct Snapshot {
		uint64_t counters[COUNTER_MAX] = {};
	};

	// Reads ENVIRONMENT_VARIABLE once and registers the process-exit report
	// when its value is exactly "1". Safe to call before Godot initializes.
	static void initialize_from_environment();
	static bool is_enabled();
	static void increment(Counter p_counter, uint64_t p_amount = 1);
	static Snapshot snapshot();

	static const char *counter_name(Counter p_counter);
	static const char *context_status(const Snapshot &p_snapshot);

	// Formats one JSON object without a trailing newline. Returns the byte
	// count excluding the null terminator, or zero when the buffer is too small.
	static size_t format_json(const Snapshot &p_snapshot, char *p_buffer, size_t p_buffer_size);

private:
	static void _report_at_exit();
};
