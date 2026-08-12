/**************************************************************************/
/*  godot_main_macos.mm                                                   */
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

#import "godot_application.h"
#import "os_macos.h"

#include "core/profiling/profiling.h"
#include "main/main.h"

#include "platform/macos/gpu_offscreen_cli_macos.h"

#if defined(METAL_ENABLED)
#include "drivers/metal/metal_runtime_diagnostics.h"
#endif

#if defined(ASAN_ENABLED)
#include <sys/resource.h>
#endif

__attribute__((visibility("default"))) int main(int argc, char **argv) {
#if defined(METAL_ENABLED)
	// Register before OS selection so early argument/startup failures and
	// --help/--version controls still emit an explicit zero-state report.
	MetalRuntimeDiagnostics::initialize_from_environment();
#endif
	godot_init_profiler();

#if defined(VULKAN_ENABLED)
	setenv("MVK_CONFIG_FULL_IMAGE_VIEW_SWIZZLE", "1", 1); // MoltenVK - enable full component swizzling support.
	setenv("MVK_CONFIG_SWAPCHAIN_MIN_MAG_FILTER_USE_NEAREST", "0", 1); // MoltenVK - use linear surface scaling. TODO: remove when full DPI scaling is implemented.
#endif

#if defined(ASAN_ENABLED)
	// Note: Set stack size to be at least 30 MB (vs 8 MB default) to avoid overflow, address sanitizer can increase stack usage up to 3 times.
	struct rlimit stack_lim = { 0x1E00000, 0x1E00000 };
	setrlimit(RLIMIT_STACK, &stack_lim);
#endif

	LocalVector<char *> args;
	args.resize(argc);
	uint32_t argsc = 0;

	int wait_for_debugger = 0; // wait 5 second by default
	bool is_embedded = false;
	bool is_headless = false;
	bool is_gpu_offscreen = false;
	bool has_explicit_headless = false;
	bool has_other_display_driver = false;
	bool has_editor_request = false;
	bool has_project_manager_request = false;
	bool has_parent_window_request = false;
	bool has_gpu_offscreen_startup_gate = false;
	bool has_gpu_offscreen_startup_gate_timeout = false;
	const char *requested_rendering_driver = nullptr;
	const char *requested_rendering_method = nullptr;
	const char *requested_xr_mode = nullptr;
	bool parsing_engine_arguments = true;
	bool skip_gpu_offscreen_gate_value = false;

	for (int i = 0; i < argc; i++) {
		if (strcmp("-NSDocumentRevisionsDebugMode", argv[i]) == 0) {
			// remove "-NSDocumentRevisionsDebugMode" and the next argument
			continue;
		}

		if (strcmp("--os-debug", argv[i]) == 0) {
			i++;
			wait_for_debugger = 5000; // wait 5 seconds by default
			if (i < argc && strncmp(argv[i], "--", 2) != 0) {
				wait_for_debugger = atoi(argv[i]);
			}
			continue;
		}

		if (parsing_engine_arguments && skip_gpu_offscreen_gate_value) {
			skip_gpu_offscreen_gate_value = false;
		} else if (parsing_engine_arguments) {
			if (strcmp(OS_MacOS::gpu_offscreen_arg, argv[i]) == 0) {
				is_gpu_offscreen = true;
			} else if (strcmp("--gpu-offscreen-startup-gate", argv[i]) == 0) {
				has_gpu_offscreen_startup_gate = true;
				skip_gpu_offscreen_gate_value = i < argc - 1 && MacOSGPUOffscreenCLI::has_option_value(argv[i + 1]);
			} else if (strcmp("--gpu-offscreen-startup-gate-timeout", argv[i]) == 0) {
				has_gpu_offscreen_startup_gate_timeout = true;
				skip_gpu_offscreen_gate_value = i < argc - 1 && MacOSGPUOffscreenCLI::has_option_value(argv[i + 1]);
			} else if (strcmp("--headless", argv[i]) == 0) {
				has_explicit_headless = true;
			} else if (strcmp("--embedded", argv[i]) == 0) {
				is_embedded = true;
			} else if (strcmp("-e", argv[i]) == 0 || strcmp("--editor", argv[i]) == 0) {
				has_editor_request = true;
			} else if (strcmp("-p", argv[i]) == 0 || strcmp("--project-manager", argv[i]) == 0) {
				has_project_manager_request = true;
			} else if (strcmp("--wid", argv[i]) == 0) {
				has_parent_window_request = true;
			}

			for (size_t j = 0; j < std::size(OS_MacOS::headless_args); j++) {
				if (strcmp(OS_MacOS::headless_args[j], argv[i]) == 0) {
					is_headless = true;
					break;
				}
			}

			if (i < argc - 1 && strcmp("--display-driver", argv[i]) == 0) {
				if (strcmp(OS_MacOS::gpu_offscreen_display_driver, argv[i + 1]) == 0) {
					is_gpu_offscreen = true;
				} else if (strcmp("headless", argv[i + 1]) == 0) {
					is_headless = true;
					has_explicit_headless = true;
				} else if (strcmp("embedded", argv[i + 1]) == 0) {
					is_embedded = true;
				} else {
					has_other_display_driver = true;
				}
			} else if (i < argc - 1 && strcmp("--rendering-driver", argv[i]) == 0) {
				requested_rendering_driver = argv[i + 1];
			} else if (i < argc - 1 && strcmp("--rendering-method", argv[i]) == 0) {
				requested_rendering_method = argv[i + 1];
			} else if (i < argc - 1 && strcmp("--xr-mode", argv[i]) == 0) {
				requested_xr_mode = argv[i + 1];
			}

			if (strcmp("--", argv[i]) == 0 || strcmp("++", argv[i]) == 0) {
				parsing_engine_arguments = false;
			}
		}

		args.ptr()[argsc] = argv[i];
		argsc++;
	}

#if defined(METAL_ENABLED)
	MetalRuntimeDiagnostics::set_gpu_offscreen_mode(is_gpu_offscreen);
#endif

	if ((has_gpu_offscreen_startup_gate || has_gpu_offscreen_startup_gate_timeout) && !is_gpu_offscreen) {
		fprintf(stderr, "ERROR: --gpu-offscreen-startup-gate options require macOS GPU offscreen mode.\n");
		godot_cleanup_profiler();
		return EXIT_FAILURE;
	}
	if (has_gpu_offscreen_startup_gate_timeout && !has_gpu_offscreen_startup_gate) {
		fprintf(stderr, "ERROR: --gpu-offscreen-startup-gate-timeout requires --gpu-offscreen-startup-gate.\n");
		godot_cleanup_profiler();
		return EXIT_FAILURE;
	}
#if !defined(THREADS_ENABLED)
	if (has_gpu_offscreen_startup_gate || has_gpu_offscreen_startup_gate_timeout) {
		fprintf(stderr, "ERROR: --gpu-offscreen-startup-gate requires a build with threading support.\n");
		godot_cleanup_profiler();
		return EXIT_FAILURE;
	}
#endif

	if (is_gpu_offscreen) {
		const char *conflict = nullptr;
		if (has_explicit_headless) {
			conflict = "headless mode";
		} else if (is_embedded) {
			conflict = "embedded mode";
		} else if (has_other_display_driver) {
			conflict = "another display driver";
		} else if (has_editor_request) {
			conflict = "editor mode";
		} else if (has_project_manager_request) {
			conflict = "project manager mode";
		} else if (has_parent_window_request) {
			conflict = "an embedded parent window";
		} else if (requested_rendering_driver && strcmp("metal", requested_rendering_driver) != 0) {
			conflict = "a non-Metal rendering driver";
		} else if (requested_rendering_method && strcmp("forward_plus", requested_rendering_method) != 0) {
			conflict = "a rendering method other than Forward+";
		} else if (requested_xr_mode && strcmp("off", requested_xr_mode) != 0) {
			conflict = "XR";
		}

		if (conflict) {
			fprintf(stderr, "ERROR: macOS GPU offscreen mode cannot be combined with %s.\n", conflict);
			godot_cleanup_profiler();
			return EXIT_FAILURE;
		}

#if !defined(METAL_ENABLED) || !defined(RD_ENABLED)
		fprintf(stderr, "ERROR: macOS GPU offscreen mode requires a build with Metal and RenderingDevice enabled.\n");
		godot_cleanup_profiler();
		return EXIT_FAILURE;
#endif
	}

	uint32_t remaining_args = argsc - 1;

	OS_MacOS *os = nullptr;
	if (is_gpu_offscreen) {
		os = memnew(OS_MacOS_Offscreen(args[0], remaining_args, remaining_args > 0 ? &args[1] : nullptr));
	} else if (is_embedded) {
#ifdef TOOLS_ENABLED
		os = memnew(OS_MacOS_Embedded(args[0], remaining_args, remaining_args > 0 ? &args[1] : nullptr));
#else
		WARN_PRINT("Embedded mode is not supported in release builds.");
		return EXIT_FAILURE;
#endif
	} else if (is_headless) {
		os = memnew(OS_MacOS_Headless(args[0], remaining_args, remaining_args > 0 ? &args[1] : nullptr));
	} else {
		os = memnew(OS_MacOS_NSApp(args[0], remaining_args, remaining_args > 0 ? &args[1] : nullptr));
	}

#ifdef TOOLS_ENABLED
	if (wait_for_debugger > 0) {
		os->wait_for_debugger(wait_for_debugger);
		print_verbose("Continuing execution.");
	}
#else
	if (wait_for_debugger > 0) {
		WARN_PRINT("--os-debug is not supported in release builds.");
	}
#endif

	if (is_embedded || is_gpu_offscreen) {
		// Embedded and GPU offscreen processes must not claim a Dock icon, focus,
		// or a foreground application lifecycle.
		ProcessSerialNumber psn = { 0, kCurrentProcess };
		(void)TransformProcessType(&psn, kProcessTransformToBackgroundApplication);
	}

#if defined(METAL_ENABLED)
	if (MetalRuntimeDiagnostics::is_enabled() && !is_headless) {
		NSRunningApplication *current_application = [NSRunningApplication currentApplication];
		MetalRuntimeDiagnostics::set_process_activation_policy(static_cast<int32_t>(current_application.activationPolicy));
		MetalRuntimeDiagnostics::sample_process_resources();
	}
#endif

	// We must override main when testing is enabled.
	TEST_MAIN_OVERRIDE

	os->run();

	// Note: `os->run()` will never return if `OS_MacOS_NSApp` is used. Use `OS_MacOS_NSApp::cleanup()` for cleanup.

	int exit_code = os->get_exit_code();

	memdelete(os);

	godot_cleanup_profiler();
	return exit_code;
}
