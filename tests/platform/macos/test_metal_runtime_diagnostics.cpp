/**************************************************************************/
/*  test_metal_runtime_diagnostics.cpp                                    */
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

#include "tests/test_macros.h"

TEST_FORCE_LINK(test_metal_runtime_diagnostics)

#if defined(MACOS_ENABLED) && defined(METAL_ENABLED)

#include "drivers/metal/metal_runtime_diagnostics.h"

#include <string>

namespace TestMetalRuntimeDiagnostics {

TEST_CASE("[Metal][macOS] Runtime diagnostic context status is explicit") {
	MetalRuntimeDiagnostics::Snapshot snapshot;
	CHECK(std::string(MetalRuntimeDiagnostics::context_status(snapshot)) == "not_initialized");

	snapshot.counters[MetalRuntimeDiagnostics::METAL_CONTEXT_INITIALIZE_CALLS] = 1;
	CHECK(std::string(MetalRuntimeDiagnostics::context_status(snapshot)) == "initialization_incomplete");

	snapshot.counters[MetalRuntimeDiagnostics::METAL_CONTEXT_INITIALIZE_FAILURES] = 1;
	CHECK(std::string(MetalRuntimeDiagnostics::context_status(snapshot)) == "initialization_failed");

	snapshot.counters[MetalRuntimeDiagnostics::METAL_CONTEXT_INITIALIZE_FAILURES] = 0;
	snapshot.counters[MetalRuntimeDiagnostics::METAL_CONTEXT_INITIALIZE_SUCCESSES] = 1;
	CHECK(std::string(MetalRuntimeDiagnostics::context_status(snapshot)) == "initialized");

	snapshot.counters[MetalRuntimeDiagnostics::METAL_CONTEXT_INITIALIZE_CALLS] = 2;
	CHECK(std::string(MetalRuntimeDiagnostics::context_status(snapshot)) == "initialized_with_incomplete_attempts");

	snapshot.counters[MetalRuntimeDiagnostics::METAL_CONTEXT_INITIALIZE_FAILURES] = 1;
	CHECK(std::string(MetalRuntimeDiagnostics::context_status(snapshot)) == "initialized_with_failures");
}

TEST_CASE("[Metal][macOS] Runtime diagnostic JSON has stable names and values") {
	MetalRuntimeDiagnostics::Snapshot snapshot;
	for (uint32_t i = 0; i < MetalRuntimeDiagnostics::COUNTER_MAX; i++) {
		snapshot.counters[i] = i + 3;
	}
	for (uint32_t i = 0; i < MetalRuntimeDiagnostics::GAUGE_MAX; i++) {
		snapshot.gauges[i] = (i + 1) * 4096;
	}
	snapshot.process_nice = 5;
	snapshot.process_qos_relative_priority = -2;
	snapshot.process_activation_policy = 2;
	snapshot.gpu_offscreen_mode = true;
	// Keep context status internally consistent for this serialization check.
	snapshot.counters[MetalRuntimeDiagnostics::METAL_CONTEXT_INITIALIZE_CALLS] = 1;
	snapshot.counters[MetalRuntimeDiagnostics::METAL_CONTEXT_INITIALIZE_SUCCESSES] = 1;
	snapshot.counters[MetalRuntimeDiagnostics::METAL_CONTEXT_INITIALIZE_FAILURES] = 0;

	char buffer[8192];
	const size_t length = MetalRuntimeDiagnostics::format_json(snapshot, buffer, sizeof(buffer));
	REQUIRE(length > 0);
	const std::string json(buffer, length);

	CHECK(json.rfind("{\"schema\":\"godot_metal_runtime_diagnostics_v1\",\"context_status\":\"initialized\"", 0) == 0);
	CHECK(json.back() == '}');
	CHECK(json.find('\n') == std::string::npos);
	CHECK(json.find("\"gpu_offscreen_mode\":true") != std::string::npos);
	CHECK(json.find("\"process_activation_policy\":\"prohibited\"") != std::string::npos);
	CHECK(json.find("\"process_nice\":5") != std::string::npos);
	CHECK(json.find("\"process_qos_relative_priority\":-2") != std::string::npos);
	CHECK(std::string(MetalRuntimeDiagnostics::counter_name(MetalRuntimeDiagnostics::METAL_COMMAND_QUEUE_EXECUTE_CALLS_TOTAL)) == "metal_command_queue_execute_calls_total");

	for (uint32_t i = 0; i < MetalRuntimeDiagnostics::COUNTER_MAX; i++) {
		const uint64_t expected = snapshot.counters[i];
		const std::string field = std::string("\"") +
				MetalRuntimeDiagnostics::counter_name(static_cast<MetalRuntimeDiagnostics::Counter>(i)) +
				"\":" + std::to_string(expected);
		CHECK(json.find(field) != std::string::npos);
	}
	CHECK(std::string(MetalRuntimeDiagnostics::counter_name(MetalRuntimeDiagnostics::COUNTER_MAX)) == "invalid_counter");

	for (uint32_t i = 0; i < MetalRuntimeDiagnostics::GAUGE_MAX; i++) {
		const uint64_t expected = snapshot.gauges[i];
		const std::string field = std::string("\"") +
				MetalRuntimeDiagnostics::gauge_name(static_cast<MetalRuntimeDiagnostics::Gauge>(i)) +
				"\":" + std::to_string(expected);
		CHECK(json.find(field) != std::string::npos);
	}
	CHECK(std::string(MetalRuntimeDiagnostics::gauge_name(MetalRuntimeDiagnostics::GAUGE_MAX)) == "invalid_gauge");
	CHECK(std::string(MetalRuntimeDiagnostics::activation_policy_name(-1)) == "unknown");
	CHECK(std::string(MetalRuntimeDiagnostics::activation_policy_name(0)) == "regular");
	CHECK(std::string(MetalRuntimeDiagnostics::activation_policy_name(1)) == "accessory");
	CHECK(std::string(MetalRuntimeDiagnostics::activation_policy_name(2)) == "prohibited");
}

TEST_CASE("[Metal][macOS] Runtime diagnostic JSON fails closed on truncation") {
	MetalRuntimeDiagnostics::Snapshot snapshot;
	char buffer[8] = { 'x', 'x', 'x', 'x', 'x', 'x', 'x', '\0' };
	CHECK(MetalRuntimeDiagnostics::format_json(snapshot, buffer, sizeof(buffer)) == 0);
	CHECK(buffer[0] == '\0');
	CHECK(MetalRuntimeDiagnostics::format_json(snapshot, nullptr, 0) == 0);
}

} // namespace TestMetalRuntimeDiagnostics

#endif // MACOS_ENABLED && METAL_ENABLED
