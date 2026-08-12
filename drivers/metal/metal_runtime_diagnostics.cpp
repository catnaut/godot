/**************************************************************************/
/*  metal_runtime_diagnostics.cpp                                         */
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

#include "metal_runtime_diagnostics.h"

#include <array>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cinttypes>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <unordered_set>

#if defined(MACOS_ENABLED)
#include <libproc.h>
#include <pthread/qos.h>
#include <sys/resource.h>
#include <unistd.h>
#endif

namespace {

constexpr uint64_t PROCESS_SAMPLE_COMMAND_BUFFER_INTERVAL = 256;
constexpr uint64_t PROCESS_SAMPLE_EARLY_COMMAND_BUFFER_LIMIT = 64;

struct MetalRuntimeDiagnosticsState {
	std::once_flag initialize_once;
	std::atomic_bool enabled = false;
	std::array<std::atomic<uint64_t>, MetalRuntimeDiagnostics::COUNTER_MAX> counters = {};
	std::array<std::atomic<uint64_t>, MetalRuntimeDiagnostics::GAUGE_MAX> gauges = {};
	std::atomic<int32_t> process_nice = 0;
	std::atomic<uint32_t> process_qos_class = 0;
	std::atomic<int32_t> process_qos_relative_priority = 0;
	std::atomic<int32_t> process_activation_policy = -1;
	std::atomic_bool gpu_offscreen_mode = false;
	std::mutex source_hash_mutex;
	std::unordered_set<uint64_t> source_hashes;
};

MetalRuntimeDiagnosticsState &get_state() {
	static MetalRuntimeDiagnosticsState state;
	return state;
}

bool append_format(char *p_buffer, size_t p_buffer_size, size_t &r_offset, const char *p_format, ...) {
	if (r_offset >= p_buffer_size) {
		return false;
	}

	va_list arguments;
	va_start(arguments, p_format);
	const int written = vsnprintf(p_buffer + r_offset, p_buffer_size - r_offset, p_format, arguments);
	va_end(arguments);
	if (written < 0 || static_cast<size_t>(written) >= p_buffer_size - r_offset) {
		p_buffer[0] = '\0';
		return false;
	}

	r_offset += static_cast<size_t>(written);
	return true;
}

void update_peak(std::atomic<uint64_t> &r_peak, uint64_t p_value) {
	uint64_t peak = r_peak.load(std::memory_order_relaxed);
	while (peak < p_value && !r_peak.compare_exchange_weak(peak, p_value, std::memory_order_relaxed)) {
	}
}

void set_gauge(MetalRuntimeDiagnostics::Gauge p_gauge, uint64_t p_value) {
	get_state().gauges[p_gauge].store(p_value, std::memory_order_relaxed);
}

void set_gauge_and_peak(MetalRuntimeDiagnostics::Gauge p_gauge, MetalRuntimeDiagnostics::Gauge p_peak_gauge, uint64_t p_value) {
	MetalRuntimeDiagnosticsState &state = get_state();
	state.gauges[p_gauge].store(p_value, std::memory_order_relaxed);
	update_peak(state.gauges[p_peak_gauge], p_value);
}

void decrement_saturating(std::atomic<uint64_t> &r_value) {
	uint64_t value = r_value.load(std::memory_order_relaxed);
	while (value > 0 && !r_value.compare_exchange_weak(value, value - 1, std::memory_order_relaxed)) {
	}
}

} // namespace

void MetalRuntimeDiagnostics::initialize_from_environment() {
	MetalRuntimeDiagnosticsState &state = get_state();
	std::call_once(state.initialize_once, [&state]() {
		const char *value = getenv(ENVIRONMENT_VARIABLE);
		const bool enabled = value != nullptr && strcmp(value, "1") == 0;
		state.enabled.store(enabled, std::memory_order_release);
		if (enabled) {
			atexit(_report_at_exit);
		}
	});
}

bool MetalRuntimeDiagnostics::is_enabled() {
	initialize_from_environment();
	return get_state().enabled.load(std::memory_order_acquire);
}

void MetalRuntimeDiagnostics::increment(Counter p_counter, uint64_t p_amount) {
	if (!is_enabled() || p_counter >= COUNTER_MAX) {
		return;
	}
	get_state().counters[p_counter].fetch_add(p_amount, std::memory_order_relaxed);
}

void MetalRuntimeDiagnostics::sample_device_memory(uint64_t p_current_allocated_bytes, uint64_t p_recommended_max_working_set_bytes) {
	if (!is_enabled()) {
		return;
	}
	set_gauge_and_peak(METAL_DEVICE_CURRENT_ALLOCATED_BYTES, METAL_DEVICE_PEAK_ALLOCATED_BYTES, p_current_allocated_bytes);
	set_gauge(METAL_DEVICE_RECOMMENDED_MAX_WORKING_SET_BYTES, p_recommended_max_working_set_bytes);
}

void MetalRuntimeDiagnostics::command_buffer_submitted() {
	if (!is_enabled()) {
		return;
	}
	MetalRuntimeDiagnosticsState &state = get_state();
	const uint64_t submitted = state.counters[METAL_COMMAND_BUFFERS_SUBMITTED_TOTAL].fetch_add(1, std::memory_order_relaxed) + 1;
	const uint64_t in_flight = state.gauges[METAL_COMMAND_BUFFERS_IN_FLIGHT].fetch_add(1, std::memory_order_relaxed) + 1;
	update_peak(state.gauges[METAL_COMMAND_BUFFERS_IN_FLIGHT_PEAK], in_flight);
	const bool early_power_of_two_sample = submitted <= PROCESS_SAMPLE_EARLY_COMMAND_BUFFER_LIMIT &&
			(submitted & (submitted - 1)) == 0;
	if (early_power_of_two_sample || submitted % PROCESS_SAMPLE_COMMAND_BUFFER_INTERVAL == 0) {
		sample_process_resources();
	}
}

void MetalRuntimeDiagnostics::command_buffer_completed() {
	if (!is_enabled()) {
		return;
	}
	MetalRuntimeDiagnosticsState &state = get_state();
	state.counters[METAL_COMMAND_BUFFERS_COMPLETED_TOTAL].fetch_add(1, std::memory_order_relaxed);
	decrement_saturating(state.gauges[METAL_COMMAND_BUFFERS_IN_FLIGHT]);
}

void MetalRuntimeDiagnostics::set_offscreen_screen_texture_logical_bytes(uint64_t p_bytes) {
	if (!is_enabled()) {
		return;
	}
	set_gauge_and_peak(OFFSCREEN_SCREEN_TEXTURE_LOGICAL_BYTES, OFFSCREEN_SCREEN_TEXTURE_LOGICAL_BYTES_PEAK, p_bytes);
}

void MetalRuntimeDiagnostics::sample_process_resources() {
	if (!is_enabled()) {
		return;
	}
	MetalRuntimeDiagnosticsState &state = get_state();
	state.counters[PROCESS_RESOURCE_SAMPLES_TOTAL].fetch_add(1, std::memory_order_relaxed);

#if defined(MACOS_ENABLED)
	const int pid = getpid();
	proc_taskinfo task_info = {};
	if (proc_pidinfo(pid, PROC_PIDTASKINFO, 0, &task_info, sizeof(task_info)) == sizeof(task_info)) {
		state.counters[PROCESS_TASK_INFO_SAMPLES_SUCCEEDED_TOTAL].fetch_add(1, std::memory_order_relaxed);
		set_gauge_and_peak(PROCESS_RESIDENT_BYTES, PROCESS_RESIDENT_BYTES_PEAK, task_info.pti_resident_size);
		set_gauge_and_peak(PROCESS_VIRTUAL_BYTES, PROCESS_VIRTUAL_BYTES_PEAK, task_info.pti_virtual_size);
		set_gauge_and_peak(PROCESS_THREADS, PROCESS_THREADS_PEAK, static_cast<uint64_t>(task_info.pti_threadnum));
	}

	rusage_info_v4 usage = {};
	if (proc_pid_rusage(pid, RUSAGE_INFO_V4, reinterpret_cast<rusage_info_t *>(&usage)) == 0) {
		state.counters[PROCESS_RUSAGE_SAMPLES_SUCCEEDED_TOTAL].fetch_add(1, std::memory_order_relaxed);
		set_gauge(PROCESS_CPU_USER_NANOSECONDS, usage.ri_user_time);
		set_gauge(PROCESS_CPU_SYSTEM_NANOSECONDS, usage.ri_system_time);
		set_gauge_and_peak(PROCESS_PHYSICAL_FOOTPRINT_BYTES, PROCESS_PHYSICAL_FOOTPRINT_BYTES_PEAK, usage.ri_phys_footprint);
		update_peak(state.gauges[PROCESS_PHYSICAL_FOOTPRINT_BYTES_PEAK], usage.ri_lifetime_max_phys_footprint);
	}

	const int fd_bytes = proc_pidinfo(pid, PROC_PIDLISTFDS, 0, nullptr, 0);
	if (fd_bytes >= 0) {
		state.counters[PROCESS_FD_SAMPLES_SUCCEEDED_TOTAL].fetch_add(1, std::memory_order_relaxed);
		set_gauge_and_peak(PROCESS_FILE_DESCRIPTORS, PROCESS_FILE_DESCRIPTORS_PEAK,
				static_cast<uint64_t>(fd_bytes) / sizeof(proc_fdinfo));
	}

	rusage basic_usage = {};
	if (getrusage(RUSAGE_SELF, &basic_usage) == 0) {
		// Darwin reports ru_maxrss in bytes, unlike Linux where it is KiB.
		update_peak(state.gauges[PROCESS_RESIDENT_BYTES_PEAK], static_cast<uint64_t>(basic_usage.ru_maxrss));
	}

	errno = 0;
	const int nice_value = getpriority(PRIO_PROCESS, 0);
	if (errno == 0) {
		state.process_nice.store(nice_value, std::memory_order_relaxed);
	}

	qos_class_t qos_class = QOS_CLASS_UNSPECIFIED;
	int relative_priority = 0;
	if (pthread_get_qos_class_np(pthread_self(), &qos_class, &relative_priority) == 0) {
		state.process_qos_class.store(static_cast<uint32_t>(qos_class), std::memory_order_relaxed);
		state.process_qos_relative_priority.store(relative_priority, std::memory_order_relaxed);
	}
#endif
}

void MetalRuntimeDiagnostics::set_gpu_offscreen_mode(bool p_enabled) {
	if (is_enabled()) {
		get_state().gpu_offscreen_mode.store(p_enabled, std::memory_order_relaxed);
	}
}

void MetalRuntimeDiagnostics::set_process_activation_policy(int32_t p_policy) {
	if (is_enabled()) {
		get_state().process_activation_policy.store(p_policy, std::memory_order_relaxed);
	}
}

uint64_t MetalRuntimeDiagnostics::timed_operation_begin() {
	if (!is_enabled()) {
		return 0;
	}
	return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
			std::chrono::steady_clock::now().time_since_epoch())
					.count());
}

void MetalRuntimeDiagnostics::timed_operation_end(TimedOperation p_operation, uint64_t p_start_nanoseconds) {
	if (p_start_nanoseconds == 0 || p_operation >= TIMED_OPERATION_MAX || !is_enabled()) {
		return;
	}

	static constexpr Counter COUNTERS[TIMED_OPERATION_MAX] = {
		METAL_SHADER_LIBRARY_SOURCE_COMPILES_TOTAL,
		METAL_SHADER_LIBRARY_BINARY_LOADS_TOTAL,
		METAL_RENDER_PIPELINE_CREATES_TOTAL,
		METAL_COMPUTE_PIPELINE_CREATES_TOTAL,
	};
	static constexpr Gauge TOTALS[TIMED_OPERATION_MAX] = {
		METAL_SHADER_LIBRARY_SOURCE_COMPILE_NANOSECONDS_TOTAL,
		METAL_SHADER_LIBRARY_BINARY_LOAD_NANOSECONDS_TOTAL,
		METAL_RENDER_PIPELINE_CREATE_NANOSECONDS_TOTAL,
		METAL_COMPUTE_PIPELINE_CREATE_NANOSECONDS_TOTAL,
	};
	static constexpr Gauge MAXIMUMS[TIMED_OPERATION_MAX] = {
		METAL_SHADER_LIBRARY_SOURCE_COMPILE_NANOSECONDS_MAX,
		METAL_SHADER_LIBRARY_BINARY_LOAD_NANOSECONDS_MAX,
		METAL_RENDER_PIPELINE_CREATE_NANOSECONDS_MAX,
		METAL_COMPUTE_PIPELINE_CREATE_NANOSECONDS_MAX,
	};

	const uint64_t now_nanoseconds = static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
			std::chrono::steady_clock::now().time_since_epoch())
					.count());
	if (now_nanoseconds < p_start_nanoseconds) {
		return;
	}
	const uint64_t elapsed_nanoseconds = now_nanoseconds - p_start_nanoseconds;
	MetalRuntimeDiagnosticsState &state = get_state();
	state.counters[COUNTERS[p_operation]].fetch_add(1, std::memory_order_relaxed);
	state.gauges[TOTALS[p_operation]].fetch_add(elapsed_nanoseconds, std::memory_order_relaxed);
	update_peak(state.gauges[MAXIMUMS[p_operation]], elapsed_nanoseconds);
}

void MetalRuntimeDiagnostics::observe_shader_library_source_hash(uint64_t p_hash) {
	if (!is_enabled()) {
		return;
	}

	MetalRuntimeDiagnosticsState &state = get_state();
	std::lock_guard<std::mutex> lock(state.source_hash_mutex);
	if (state.source_hashes.insert(p_hash).second) {
		state.counters[METAL_SHADER_LIBRARY_SOURCE_HASHES_UNIQUE_TOTAL].fetch_add(1, std::memory_order_relaxed);
		state.gauges[METAL_SHADER_LIBRARY_SOURCE_HASH_FINGERPRINT_64].fetch_xor(p_hash, std::memory_order_relaxed);
	} else {
		state.counters[METAL_SHADER_LIBRARY_SOURCE_HASH_REUSES_TOTAL].fetch_add(1, std::memory_order_relaxed);
	}
}

MetalRuntimeDiagnostics::Snapshot MetalRuntimeDiagnostics::snapshot() {
	Snapshot result;
	MetalRuntimeDiagnosticsState &state = get_state();
	for (uint32_t i = 0; i < COUNTER_MAX; i++) {
		result.counters[i] = state.counters[i].load(std::memory_order_relaxed);
	}
	for (uint32_t i = 0; i < GAUGE_MAX; i++) {
		result.gauges[i] = state.gauges[i].load(std::memory_order_relaxed);
	}
	result.process_nice = state.process_nice.load(std::memory_order_relaxed);
	result.process_qos_class = state.process_qos_class.load(std::memory_order_relaxed);
	result.process_qos_relative_priority = state.process_qos_relative_priority.load(std::memory_order_relaxed);
	result.process_activation_policy = state.process_activation_policy.load(std::memory_order_relaxed);
	result.gpu_offscreen_mode = state.gpu_offscreen_mode.load(std::memory_order_relaxed);
	return result;
}

const char *MetalRuntimeDiagnostics::counter_name(Counter p_counter) {
	static constexpr const char *NAMES[COUNTER_MAX] = {
		"metal_context_initialize_calls",
		"metal_context_initialize_successes",
		"metal_context_initialize_failures",
		"rendering_context_window_create_calls",
		"metal_surface_create_calls",
		"metal_layer_backed_surface_create_calls",
		"metal_surface_layer_create_calls",
		"metal_legacy_offscreen_surface_create_calls",
		"metal_swap_chain_create_calls",
		"metal_swap_chain_acquire_framebuffer_calls",
		"metal_layer_next_drawable_calls",
		"metal_layer_next_drawable_successes",
		"metal_surface_present_calls",
		"metal_surface_next_drawable_calls",
		"metal_surface_next_drawable_successes",
		"metal_present_requests_enqueued",
		"metal_present_api_calls",
		"metal_command_buffer_present_drawable_calls",
		"metal_drawable_present_calls",
		"metal_drawable_presented_callbacks",
		"metal_command_queue_execute_calls_total",
		"metal_command_queue_execute_and_present_calls",
		"metal_command_queue_execute_and_present_swap_chain_arguments",
		"metal_command_buffers_submitted_total",
		"metal_command_buffers_completed_total",
		"process_resource_samples_total",
		"process_task_info_samples_succeeded_total",
		"process_rusage_samples_succeeded_total",
		"process_fd_samples_succeeded_total",
		"metal_shader_library_memory_cache_hits_total",
		"metal_shader_library_memory_cache_misses_total",
		"metal_shader_library_source_compiles_total",
		"metal_shader_library_binary_loads_total",
		"metal_shader_library_source_hashes_unique_total",
		"metal_shader_library_source_hash_reuses_total",
		"metal_render_pipeline_creates_total",
		"metal_compute_pipeline_creates_total",
	};

	if (p_counter >= COUNTER_MAX) {
		return "invalid_counter";
	}
	return NAMES[p_counter];
}

const char *MetalRuntimeDiagnostics::gauge_name(Gauge p_gauge) {
	static constexpr const char *NAMES[GAUGE_MAX] = {
		"metal_device_current_allocated_bytes",
		"metal_device_peak_allocated_bytes",
		"metal_device_recommended_max_working_set_bytes",
		"metal_command_buffers_in_flight",
		"metal_command_buffers_in_flight_peak",
		"offscreen_screen_texture_logical_bytes",
		"offscreen_screen_texture_logical_bytes_peak",
		"process_resident_bytes",
		"process_resident_bytes_peak",
		"process_physical_footprint_bytes",
		"process_physical_footprint_bytes_peak",
		"process_virtual_bytes",
		"process_virtual_bytes_peak",
		"process_threads",
		"process_threads_peak",
		"process_file_descriptors",
		"process_file_descriptors_peak",
		"process_cpu_user_nanoseconds",
		"process_cpu_system_nanoseconds",
		"metal_shader_library_source_compile_nanoseconds_total",
		"metal_shader_library_source_compile_nanoseconds_max",
		"metal_shader_library_binary_load_nanoseconds_total",
		"metal_shader_library_binary_load_nanoseconds_max",
		"metal_shader_library_source_hash_fingerprint_64",
		"metal_render_pipeline_create_nanoseconds_total",
		"metal_render_pipeline_create_nanoseconds_max",
		"metal_compute_pipeline_create_nanoseconds_total",
		"metal_compute_pipeline_create_nanoseconds_max",
	};

	if (p_gauge >= GAUGE_MAX) {
		return "invalid_gauge";
	}
	return NAMES[p_gauge];
}

const char *MetalRuntimeDiagnostics::context_status(const Snapshot &p_snapshot) {
	const uint64_t initialize_calls = p_snapshot.counters[METAL_CONTEXT_INITIALIZE_CALLS];
	const uint64_t initialize_successes = p_snapshot.counters[METAL_CONTEXT_INITIALIZE_SUCCESSES];
	const uint64_t initialize_failures = p_snapshot.counters[METAL_CONTEXT_INITIALIZE_FAILURES];
	if (initialize_calls == 0) {
		return "not_initialized";
	}
	if (initialize_successes == 0 && initialize_failures > 0) {
		return "initialization_failed";
	}
	if (initialize_successes == 0) {
		return "initialization_incomplete";
	}
	if (initialize_failures > 0) {
		return "initialized_with_failures";
	}
	if (initialize_successes < initialize_calls) {
		return "initialized_with_incomplete_attempts";
	}
	return "initialized";
}

const char *MetalRuntimeDiagnostics::qos_class_name(uint32_t p_qos_class) {
#if defined(MACOS_ENABLED)
	switch (static_cast<qos_class_t>(p_qos_class)) {
		case QOS_CLASS_USER_INTERACTIVE:
			return "user_interactive";
		case QOS_CLASS_USER_INITIATED:
			return "user_initiated";
		case QOS_CLASS_DEFAULT:
			return "default";
		case QOS_CLASS_UTILITY:
			return "utility";
		case QOS_CLASS_BACKGROUND:
			return "background";
		case QOS_CLASS_UNSPECIFIED:
		default:
			return "unspecified";
	}
#else
	return "unsupported";
#endif
}

const char *MetalRuntimeDiagnostics::activation_policy_name(int32_t p_policy) {
	// NSApplicationActivationPolicy values are stable ABI. Keeping AppKit out of
	// this C++ translation unit also ensures diagnostics cannot instantiate NSApp.
	switch (p_policy) {
		case 0:
			return "regular";
		case 1:
			return "accessory";
		case 2:
			return "prohibited";
		default:
			return "unknown";
	}
}

size_t MetalRuntimeDiagnostics::format_json(const Snapshot &p_snapshot, char *p_buffer, size_t p_buffer_size) {
	if (p_buffer == nullptr || p_buffer_size == 0) {
		return 0;
	}
	p_buffer[0] = '\0';

	size_t offset = 0;
	if (!append_format(p_buffer, p_buffer_size, offset,
				"{\"schema\":\"%s\",\"context_status\":\"%s\",\"gpu_offscreen_mode\":%s,\"process_activation_policy\":\"%s\",\"process_qos_class\":\"%s\",\"process_nice\":%" PRId32 ",\"process_qos_relative_priority\":%" PRId32,
				SCHEMA,
				context_status(p_snapshot),
				p_snapshot.gpu_offscreen_mode ? "true" : "false",
				activation_policy_name(p_snapshot.process_activation_policy),
				qos_class_name(p_snapshot.process_qos_class),
				p_snapshot.process_nice,
				p_snapshot.process_qos_relative_priority)) {
		return 0;
	}

	for (uint32_t i = 0; i < COUNTER_MAX; i++) {
		if (!append_format(p_buffer, p_buffer_size, offset,
					",\"%s\":%" PRIu64, counter_name(static_cast<Counter>(i)), p_snapshot.counters[i])) {
			return 0;
		}
	}
	for (uint32_t i = 0; i < GAUGE_MAX; i++) {
		if (!append_format(p_buffer, p_buffer_size, offset,
					",\"%s\":%" PRIu64, gauge_name(static_cast<Gauge>(i)), p_snapshot.gauges[i])) {
			return 0;
		}
	}

	if (!append_format(p_buffer, p_buffer_size, offset, "}")) {
		return 0;
	}
	return offset;
}

void MetalRuntimeDiagnostics::_report_at_exit() {
	const Snapshot before_report = snapshot();
	if (before_report.counters[METAL_CONTEXT_INITIALIZE_CALLS] > 0 ||
			before_report.counters[PROCESS_RESOURCE_SAMPLES_TOTAL] > 0) {
		sample_process_resources();
	}
	char report[8192];
	const size_t length = format_json(snapshot(), report, sizeof(report));
	if (length == 0 || length + 1 >= sizeof(report)) {
		return;
	}
	report[length] = '\n';
	(void)fwrite(report, 1, length + 1, stderr);
	(void)fflush(stderr);
}
