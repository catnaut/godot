/**************************************************************************/
/*  cg_window_probe.mm                                                    */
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

#import <AppKit/AppKit.h>
#import <CoreGraphics/CoreGraphics.h>
#include <libproc.h>
#include <sys/proc.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <climits>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <thread>
#include <vector>

namespace {

enum Expectation {
	EXPECT_NONE,
	EXPECT_ANY,
	EXPECT_ONSCREEN,
};

struct Options {
	pid_t pid = 0;
	int timeout_ms = 5000;
	int interval_ms = 20;
	Expectation expectation = EXPECT_NONE;
};

void print_usage(const char *p_program) {
	fprintf(stderr, "Usage: %s --pid PID [--timeout-ms N] [--interval-ms N] [--expect none|any|onscreen]\n", p_program);
}

bool parse_positive_int(const char *p_value, int &r_value) {
	char *end = nullptr;
	long value = strtol(p_value, &end, 10);
	if (end == p_value || *end != '\0' || value <= 0 || value > INT_MAX) {
		return false;
	}
	r_value = static_cast<int>(value);
	return true;
}

bool parse_options(int p_argc, char **p_argv, Options &r_options) {
	for (int i = 1; i < p_argc; i++) {
		const char *argument = p_argv[i];
		if (strcmp(argument, "--pid") == 0 && i + 1 < p_argc) {
			int value = 0;
			if (!parse_positive_int(p_argv[++i], value)) {
				return false;
			}
			r_options.pid = static_cast<pid_t>(value);
		} else if (strcmp(argument, "--timeout-ms") == 0 && i + 1 < p_argc) {
			if (!parse_positive_int(p_argv[++i], r_options.timeout_ms)) {
				return false;
			}
		} else if (strcmp(argument, "--interval-ms") == 0 && i + 1 < p_argc) {
			if (!parse_positive_int(p_argv[++i], r_options.interval_ms)) {
				return false;
			}
		} else if (strcmp(argument, "--expect") == 0 && i + 1 < p_argc) {
			const char *value = p_argv[++i];
			if (strcmp(value, "none") == 0) {
				r_options.expectation = EXPECT_NONE;
			} else if (strcmp(value, "any") == 0) {
				r_options.expectation = EXPECT_ANY;
			} else if (strcmp(value, "onscreen") == 0) {
				r_options.expectation = EXPECT_ONSCREEN;
			} else {
				return false;
			}
		} else if (strcmp(argument, "--help") == 0 || strcmp(argument, "-h") == 0) {
			print_usage(p_argv[0]);
			exit(0);
		} else {
			return false;
		}
	}
	return r_options.pid > 0 && r_options.interval_ms <= r_options.timeout_ms;
}

bool windows_for_pid(CGWindowListOption p_options, pid_t p_pid, std::vector<uint32_t> &r_window_ids) {
	CFArrayRef window_info_ref = CGWindowListCopyWindowInfo(p_options, kCGNullWindowID);
	if (window_info_ref == nullptr) {
		return false;
	}
	NSArray<NSDictionary *> *window_info = CFBridgingRelease(window_info_ref);
	for (NSDictionary *entry in window_info) {
		NSNumber *owner_pid = entry[(__bridge NSString *)kCGWindowOwnerPID];
		if (owner_pid == nil || owner_pid.intValue != p_pid) {
			continue;
		}
		NSNumber *window_number = entry[(__bridge NSString *)kCGWindowNumber];
		if (window_number != nil) {
			r_window_ids.push_back(window_number.unsignedIntValue);
		}
	}
	std::sort(r_window_ids.begin(), r_window_ids.end());
	r_window_ids.erase(std::unique(r_window_ids.begin(), r_window_ids.end()), r_window_ids.end());
	return true;
}

void append_unique(std::vector<uint32_t> &r_destination, const std::vector<uint32_t> &p_source) {
	for (uint32_t id : p_source) {
		if (std::find(r_destination.begin(), r_destination.end(), id) == r_destination.end()) {
			r_destination.push_back(id);
		}
	}
}

NSArray<NSNumber *> *number_array(const std::vector<uint32_t> &p_values) {
	NSMutableArray<NSNumber *> *result = [NSMutableArray arrayWithCapacity:p_values.size()];
	for (uint32_t value : p_values) {
		[result addObject:@(value)];
	}
	return result;
}

NSArray<NSNumber *> *integer_array(const std::vector<int> &p_values) {
	NSMutableArray<NSNumber *> *result = [NSMutableArray arrayWithCapacity:p_values.size()];
	for (int value : p_values) {
		[result addObject:@(value)];
	}
	return result;
}

void append_unique(std::vector<int> &r_destination, int p_value) {
	if (std::find(r_destination.begin(), r_destination.end(), p_value) == r_destination.end()) {
		r_destination.push_back(p_value);
	}
}

void write_json(NSDictionary *p_result) {
	NSError *error = nil;
	NSData *data = [NSJSONSerialization dataWithJSONObject:p_result options:0 error:&error];
	if (data == nil) {
		fprintf(stderr, "Unable to encode result JSON: %s\n", error.localizedDescription.UTF8String);
		return;
	}
	fwrite(data.bytes, 1, data.length, stdout);
	fputc('\n', stdout);
}

} // namespace

int main(int argc, char **argv) {
	@autoreleasepool {
		Options options;
		if (!parse_options(argc, argv, options)) {
			print_usage(argv[0]);
			return 64;
		}

		using Clock = std::chrono::steady_clock;
		const Clock::time_point start = Clock::now();
		const Clock::time_point deadline = start + std::chrono::milliseconds(options.timeout_ms);
		std::vector<uint32_t> ever_all_window_ids;
		std::vector<uint32_t> ever_onscreen_window_ids;
		int samples = 0;
		int max_all_count = 0;
		int max_onscreen_count = 0;
		bool query_failed = false;
		bool saw_window = false;
		bool saw_onscreen_window = false;
		bool saw_running_application = false;
		bool ever_active = false;
		bool ever_frontmost = false;
		std::vector<int> activation_policies;
		int transient_unavailable_activation_policy_samples = 0;
		std::vector<int> unexpected_activation_policy_values;
		pid_t initial_frontmost_pid = 0;
		pid_t final_frontmost_pid = 0;
		const char *stop_reason = "timeout";

		do {
			std::vector<uint32_t> all_window_ids;
			std::vector<uint32_t> onscreen_window_ids;
			bool all_ok = windows_for_pid(kCGWindowListOptionAll, options.pid, all_window_ids);
			bool onscreen_ok = windows_for_pid(kCGWindowListOptionOnScreenOnly, options.pid, onscreen_window_ids);
			samples++;
			if (!all_ok || !onscreen_ok) {
				query_failed = true;
				stop_reason = "query_error";
				break;
			}

			max_all_count = std::max(max_all_count, static_cast<int>(all_window_ids.size()));
			max_onscreen_count = std::max(max_onscreen_count, static_cast<int>(onscreen_window_ids.size()));
			append_unique(ever_all_window_ids, all_window_ids);
			append_unique(ever_onscreen_window_ids, onscreen_window_ids);
			saw_window = saw_window || !all_window_ids.empty();
			saw_onscreen_window = saw_onscreen_window || !onscreen_window_ids.empty();

			NSRunningApplication *target_application = [NSRunningApplication runningApplicationWithProcessIdentifier:options.pid];
			if (target_application != nil) {
				saw_running_application = true;
				ever_active = ever_active || target_application.active;
				const int activation_policy = static_cast<int>(target_application.activationPolicy);
				if (activation_policy >= static_cast<int>(NSApplicationActivationPolicyRegular) && activation_policy <= static_cast<int>(NSApplicationActivationPolicyProhibited)) {
					append_unique(activation_policies, activation_policy);
				} else if (activation_policy == -1) {
					// A newly observed NSRunningApplication can transiently report -1.
					// Keep that unavailable state visible, but do not confuse it with
					// one of the three documented policies.
					transient_unavailable_activation_policy_samples++;
				} else {
					append_unique(unexpected_activation_policy_values, activation_policy);
				}
			}
			NSRunningApplication *frontmost_application = NSWorkspace.sharedWorkspace.frontmostApplication;
			const pid_t frontmost_pid = frontmost_application != nil ? frontmost_application.processIdentifier : 0;
			if (samples == 1) {
				initial_frontmost_pid = frontmost_pid;
			}
			final_frontmost_pid = frontmost_pid;
			ever_frontmost = ever_frontmost || frontmost_pid == options.pid;

			if (options.expectation == EXPECT_NONE && saw_window) {
				stop_reason = "unexpected_window";
				break;
			}
			if (options.expectation == EXPECT_ANY && saw_window) {
				stop_reason = "expected_window_seen";
				break;
			}
			if (options.expectation == EXPECT_ONSCREEN && saw_onscreen_window) {
				stop_reason = "expected_onscreen_window_seen";
				break;
			}

			// The supervising runner waits for this probe before reaping the child,
			// so kill(pid, 0) continues to succeed while a short-lived child is a
			// zombie. Public libproc BSD info distinguishes that state without
			// mutating or reaping the process.
			struct proc_bsdinfo process_info;
			const int process_info_bytes = proc_pidinfo(options.pid, PROC_PIDTBSDINFO, 0, &process_info, sizeof(process_info));
			if (process_info_bytes != static_cast<int>(sizeof(process_info))) {
				errno = 0;
				if (kill(options.pid, 0) != 0 && errno == ESRCH) {
					stop_reason = "pid_exited";
					break;
				}
				// proc_pidinfo returns zero without setting errno after the process
				// has exited, including while its parent still holds a zombie entry.
				if (process_info_bytes == 0) {
					stop_reason = "pid_exited";
					break;
				}
				query_failed = true;
				stop_reason = "process_query_error";
				break;
			} else if (process_info.pbi_status == SZOMB) {
				stop_reason = "pid_exited";
				break;
			}

			std::this_thread::sleep_for(std::chrono::milliseconds(options.interval_ms));
		} while (Clock::now() < deadline);

		std::sort(ever_all_window_ids.begin(), ever_all_window_ids.end());
		std::sort(ever_onscreen_window_ids.begin(), ever_onscreen_window_ids.end());
		std::sort(activation_policies.begin(), activation_policies.end());
		std::sort(unexpected_activation_policy_values.begin(), unexpected_activation_policy_values.end());
		const auto elapsed_ms = std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - start).count();
		const bool matched = !query_failed && ((options.expectation == EXPECT_NONE && !saw_window) || (options.expectation == EXPECT_ANY && saw_window) || (options.expectation == EXPECT_ONSCREEN && saw_onscreen_window));
		NSString *expectation_name = @"none";
		if (options.expectation == EXPECT_ANY) {
			expectation_name = @"any";
		} else if (options.expectation == EXPECT_ONSCREEN) {
			expectation_name = @"onscreen";
		}

		NSDictionary *result = @{
			@"schema_version" : @2,
			@"tool" : @"cg_window_probe",
			@"pid" : @(options.pid),
			@"expectation" : expectation_name,
			@"matched" : @(matched),
			@"samples" : @(samples),
			@"elapsed_ms" : @(elapsed_ms),
			@"stop_reason" : [NSString stringWithUTF8String:stop_reason],
			@"max_all_window_count" : @(max_all_count),
			@"max_onscreen_window_count" : @(max_onscreen_count),
			@"ever_all_window_ids" : number_array(ever_all_window_ids),
			@"ever_onscreen_window_ids" : number_array(ever_onscreen_window_ids),
			@"query_failed" : @(query_failed),
			@"running_application_observed" : @(saw_running_application),
			@"ever_active" : @(ever_active),
			@"ever_frontmost" : @(ever_frontmost),
			@"activation_policies" : integer_array(activation_policies),
			@"transient_unavailable_activation_policy_samples" : @(transient_unavailable_activation_policy_samples),
			@"unexpected_activation_policy_values" : integer_array(unexpected_activation_policy_values),
			@"initial_frontmost_pid" : @(initial_frontmost_pid),
			@"final_frontmost_pid" : @(final_frontmost_pid),
		};
		write_json(result);
		if (query_failed) {
			return 3;
		}
		return matched ? 0 : 2;
	}
}
