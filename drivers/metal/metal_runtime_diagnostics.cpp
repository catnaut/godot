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
#include <cstdarg>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>

namespace {

struct MetalRuntimeDiagnosticsState {
	std::once_flag initialize_once;
	std::atomic_bool enabled = false;
	std::array<std::atomic<uint64_t>, MetalRuntimeDiagnostics::COUNTER_MAX> counters = {};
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

MetalRuntimeDiagnostics::Snapshot MetalRuntimeDiagnostics::snapshot() {
	Snapshot result;
	MetalRuntimeDiagnosticsState &state = get_state();
	for (uint32_t i = 0; i < COUNTER_MAX; i++) {
		result.counters[i] = state.counters[i].load(std::memory_order_relaxed);
	}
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
	};

	if (p_counter >= COUNTER_MAX) {
		return "invalid_counter";
	}
	return NAMES[p_counter];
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

size_t MetalRuntimeDiagnostics::format_json(const Snapshot &p_snapshot, char *p_buffer, size_t p_buffer_size) {
	if (p_buffer == nullptr || p_buffer_size == 0) {
		return 0;
	}
	p_buffer[0] = '\0';

	size_t offset = 0;
	if (!append_format(p_buffer, p_buffer_size, offset,
			"{\"schema\":\"%s\",\"context_status\":\"%s\"", SCHEMA, context_status(p_snapshot))) {
		return 0;
	}

	for (uint32_t i = 0; i < COUNTER_MAX; i++) {
		if (!append_format(p_buffer, p_buffer_size, offset,
				",\"%s\":%" PRIu64, counter_name(static_cast<Counter>(i)), p_snapshot.counters[i])) {
			return 0;
		}
	}

	if (!append_format(p_buffer, p_buffer_size, offset, "}")) {
		return 0;
	}
	return offset;
}

void MetalRuntimeDiagnostics::_report_at_exit() {
	char report[4096];
	const size_t length = format_json(snapshot(), report, sizeof(report));
	if (length == 0 || length + 1 >= sizeof(report)) {
		return;
	}
	report[length] = '\n';
	(void)fwrite(report, 1, length + 1, stderr);
	(void)fflush(stderr);
}
