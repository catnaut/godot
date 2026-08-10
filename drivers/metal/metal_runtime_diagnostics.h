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
		METAL_COMMAND_BUFFERS_SUBMITTED_TOTAL,
		METAL_COMMAND_BUFFERS_COMPLETED_TOTAL,
		PROCESS_RESOURCE_SAMPLES_TOTAL,
		PROCESS_TASK_INFO_SAMPLES_SUCCEEDED_TOTAL,
		PROCESS_RUSAGE_SAMPLES_SUCCEEDED_TOTAL,
		PROCESS_FD_SAMPLES_SUCCEEDED_TOTAL,
		METAL_SHADER_LIBRARY_MEMORY_CACHE_HITS_TOTAL,
		METAL_SHADER_LIBRARY_MEMORY_CACHE_MISSES_TOTAL,
		METAL_SHADER_LIBRARY_SOURCE_COMPILES_TOTAL,
		METAL_SHADER_LIBRARY_BINARY_LOADS_TOTAL,
		METAL_SHADER_LIBRARY_SOURCE_HASHES_UNIQUE_TOTAL,
		METAL_SHADER_LIBRARY_SOURCE_HASH_REUSES_TOTAL,
		METAL_RENDER_PIPELINE_CREATES_TOTAL,
		METAL_COMPUTE_PIPELINE_CREATES_TOTAL,
		COUNTER_MAX,
	};

	enum Gauge : uint32_t {
		METAL_DEVICE_CURRENT_ALLOCATED_BYTES,
		METAL_DEVICE_PEAK_ALLOCATED_BYTES,
		METAL_DEVICE_RECOMMENDED_MAX_WORKING_SET_BYTES,
		METAL_COMMAND_BUFFERS_IN_FLIGHT,
		METAL_COMMAND_BUFFERS_IN_FLIGHT_PEAK,
		OFFSCREEN_SCREEN_TEXTURE_LOGICAL_BYTES,
		OFFSCREEN_SCREEN_TEXTURE_LOGICAL_BYTES_PEAK,
		PROCESS_RESIDENT_BYTES,
		PROCESS_RESIDENT_BYTES_PEAK,
		PROCESS_PHYSICAL_FOOTPRINT_BYTES,
		PROCESS_PHYSICAL_FOOTPRINT_BYTES_PEAK,
		PROCESS_VIRTUAL_BYTES,
		PROCESS_VIRTUAL_BYTES_PEAK,
		PROCESS_THREADS,
		PROCESS_THREADS_PEAK,
		PROCESS_FILE_DESCRIPTORS,
		PROCESS_FILE_DESCRIPTORS_PEAK,
		PROCESS_CPU_USER_NANOSECONDS,
		PROCESS_CPU_SYSTEM_NANOSECONDS,
		METAL_SHADER_LIBRARY_SOURCE_COMPILE_NANOSECONDS_TOTAL,
		METAL_SHADER_LIBRARY_SOURCE_COMPILE_NANOSECONDS_MAX,
		METAL_SHADER_LIBRARY_BINARY_LOAD_NANOSECONDS_TOTAL,
		METAL_SHADER_LIBRARY_BINARY_LOAD_NANOSECONDS_MAX,
		METAL_SHADER_LIBRARY_SOURCE_HASH_FINGERPRINT_64,
		METAL_RENDER_PIPELINE_CREATE_NANOSECONDS_TOTAL,
		METAL_RENDER_PIPELINE_CREATE_NANOSECONDS_MAX,
		METAL_COMPUTE_PIPELINE_CREATE_NANOSECONDS_TOTAL,
		METAL_COMPUTE_PIPELINE_CREATE_NANOSECONDS_MAX,
		GAUGE_MAX,
	};

	enum TimedOperation : uint32_t {
		TIMED_SHADER_LIBRARY_SOURCE_COMPILE,
		TIMED_SHADER_LIBRARY_BINARY_LOAD,
		TIMED_RENDER_PIPELINE_CREATE,
		TIMED_COMPUTE_PIPELINE_CREATE,
		TIMED_OPERATION_MAX,
	};

	struct Snapshot {
		uint64_t counters[COUNTER_MAX] = {};
		uint64_t gauges[GAUGE_MAX] = {};
		int32_t process_nice = 0;
		uint32_t process_qos_class = 0;
		int32_t process_qos_relative_priority = 0;
		int32_t process_activation_policy = -1;
		bool gpu_offscreen_mode = false;
	};

	// Reads ENVIRONMENT_VARIABLE once and registers the process-exit report
	// when its value is exactly "1". Safe to call before Godot initializes.
	static void initialize_from_environment();
	static bool is_enabled();
	static void increment(Counter p_counter, uint64_t p_amount = 1);
	static void sample_device_memory(uint64_t p_current_allocated_bytes, uint64_t p_recommended_max_working_set_bytes);
	static void command_buffer_submitted();
	static void command_buffer_completed();
	static void set_offscreen_screen_texture_logical_bytes(uint64_t p_bytes);
	static void sample_process_resources();
	static void set_gpu_offscreen_mode(bool p_enabled);
	static void set_process_activation_policy(int32_t p_policy);
	// Returns zero while diagnostics are disabled. Passing that zero back to
	// timed_operation_end() is a no-op, keeping the default path free of clock
	// reads and aggregate updates.
	static uint64_t timed_operation_begin();
	static void timed_operation_end(TimedOperation p_operation, uint64_t p_start_nanoseconds);
	// Tracks truncated source hashes only while diagnostics are enabled. The
	// fingerprint is an order-independent XOR over hashes first seen by the
	// process; the unique/reuse counters retain the unambiguous cardinalities.
	static void observe_shader_library_source_hash(uint64_t p_hash);
	static Snapshot snapshot();

	static const char *counter_name(Counter p_counter);
	static const char *gauge_name(Gauge p_gauge);
	static const char *context_status(const Snapshot &p_snapshot);
	static const char *qos_class_name(uint32_t p_qos_class);
	static const char *activation_policy_name(int32_t p_policy);

	// Formats one JSON object without a trailing newline. Returns the byte
	// count excluding the null terminator, or zero when the buffer is too small.
	static size_t format_json(const Snapshot &p_snapshot, char *p_buffer, size_t p_buffer_size);

private:
	static void _report_at_exit();
};
