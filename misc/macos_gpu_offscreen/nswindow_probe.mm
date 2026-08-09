/**************************************************************************/
/*  nswindow_probe.mm                                                     */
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
#include <fcntl.h>
#import <objc/runtime.h>
#include <strings.h>
#include <unistd.h>

#include <atomic>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#if __has_include(<execinfo.h>)
#include <execinfo.h>
#define GODOT_WINDOW_PROBE_HAS_BACKTRACE 1
#else
#define GODOT_WINDOW_PROBE_HAS_BACKTRACE 0
#endif

namespace {

enum HookClass {
	HOOK_CLASS_WINDOW,
	HOOK_CLASS_PANEL,
	HOOK_CLASS_COUNT,
};

std::atomic<uint64_t> initializer_count{ 0 };
std::atomic<int> installed_hook_count{ 0 };
thread_local unsigned int initializer_depth = 0;

Class panel_class = Nil;
int output_fd = STDERR_FILENO;
bool owns_output_fd = false;
bool abort_on_initializer = false;
bool backtrace_on_abort = true;
int abort_exit_code = 86;

IMP original_init[HOOK_CLASS_COUNT] = {};
IMP original_init_with_coder[HOOK_CLASS_COUNT] = {};
IMP original_init_with_content_rect[HOOK_CLASS_COUNT] = {};
IMP original_init_with_content_rect_screen[HOOK_CLASS_COUNT] = {};
IMP original_init_with_window_ref[HOOK_CLASS_COUNT] = {};

using InitIMP = id (*)(id, SEL);
using InitWithCoderIMP = id (*)(id, SEL, NSCoder *);
using InitWithContentRectIMP = id (*)(id, SEL, NSRect, NSWindowStyleMask, NSBackingStoreType, BOOL);
using InitWithContentRectScreenIMP = id (*)(id, SEL, NSRect, NSWindowStyleMask, NSBackingStoreType, BOOL, NSScreen *);
using InitWithWindowRefIMP = id (*)(id, SEL, void *);

void write_all(int p_fd, const char *p_data, size_t p_size) {
	while (p_size > 0) {
		ssize_t written = write(p_fd, p_data, p_size);
		if (written > 0) {
			p_data += written;
			p_size -= static_cast<size_t>(written);
			continue;
		}
		if (written < 0 && errno == EINTR) {
			continue;
		}
		break;
	}
}

bool env_truthy(const char *p_name, bool p_default) {
	const char *value = getenv(p_name);
	if (value == nullptr || value[0] == '\0') {
		return p_default;
	}
	return strcmp(value, "0") != 0 && strcasecmp(value, "false") != 0 && strcasecmp(value, "no") != 0;
}

HookClass hook_class_for_object(id p_object) {
	if (panel_class == Nil) {
		return HOOK_CLASS_WINDOW;
	}
	Class object_class = object_getClass(p_object);
	for (Class current = object_class; current != Nil; current = class_getSuperclass(current)) {
		if (current == panel_class) {
			return HOOK_CLASS_PANEL;
		}
	}
	return HOOK_CLASS_WINDOW;
}

void record_initializer(id p_object, SEL p_selector) {
	const uint64_t count = initializer_count.fetch_add(1, std::memory_order_relaxed) + 1;
	const char *class_name = object_getClassName(p_object);
	const char *selector_name = sel_getName(p_selector);
	char record[1024];
	int length = snprintf(record, sizeof(record),
			"{\"event\":\"nswindow_initializer\",\"pid\":%d,\"count\":%llu,\"class\":\"%s\",\"selector\":\"%s\"}\n",
			getpid(), static_cast<unsigned long long>(count), class_name != nullptr ? class_name : "", selector_name != nullptr ? selector_name : "");
	if (length > 0) {
		write_all(output_fd, record, static_cast<size_t>(length) < sizeof(record) ? static_cast<size_t>(length) : sizeof(record) - 1);
	}

	if (!abort_on_initializer) {
		return;
	}

	if (backtrace_on_abort) {
		const char *heading = "godot_nswindow_probe: NSWindow initializer backtrace follows\n";
		write_all(STDERR_FILENO, heading, strlen(heading));
#if GODOT_WINDOW_PROBE_HAS_BACKTRACE
		void *frames[64];
		int frame_count = backtrace(frames, 64);
		backtrace_symbols_fd(frames, frame_count, STDERR_FILENO);
#endif
	}
	_exit(abort_exit_code);
}

class InitializerScope {
	bool outermost = false;

public:
	InitializerScope(id p_object, SEL p_selector) {
		outermost = initializer_depth++ == 0;
		if (outermost) {
			record_initializer(p_object, p_selector);
		}
	}

	~InitializerScope() {
		initializer_depth--;
	}
};

id probe_init(id p_self, SEL p_cmd) {
	InitializerScope scope(p_self, p_cmd);
	HookClass hook_class = hook_class_for_object(p_self);
	return reinterpret_cast<InitIMP>(original_init[hook_class])(p_self, p_cmd);
}

id probe_init_with_coder(id p_self, SEL p_cmd, NSCoder *p_coder) {
	InitializerScope scope(p_self, p_cmd);
	HookClass hook_class = hook_class_for_object(p_self);
	return reinterpret_cast<InitWithCoderIMP>(original_init_with_coder[hook_class])(p_self, p_cmd, p_coder);
}

id probe_init_with_content_rect(id p_self, SEL p_cmd, NSRect p_rect, NSWindowStyleMask p_style, NSBackingStoreType p_backing, BOOL p_defer) {
	InitializerScope scope(p_self, p_cmd);
	HookClass hook_class = hook_class_for_object(p_self);
	return reinterpret_cast<InitWithContentRectIMP>(original_init_with_content_rect[hook_class])(p_self, p_cmd, p_rect, p_style, p_backing, p_defer);
}

id probe_init_with_content_rect_screen(id p_self, SEL p_cmd, NSRect p_rect, NSWindowStyleMask p_style, NSBackingStoreType p_backing, BOOL p_defer, NSScreen *p_screen) {
	InitializerScope scope(p_self, p_cmd);
	HookClass hook_class = hook_class_for_object(p_self);
	return reinterpret_cast<InitWithContentRectScreenIMP>(original_init_with_content_rect_screen[hook_class])(p_self, p_cmd, p_rect, p_style, p_backing, p_defer, p_screen);
}

id probe_init_with_window_ref(id p_self, SEL p_cmd, void *p_window_ref) {
	InitializerScope scope(p_self, p_cmd);
	HookClass hook_class = hook_class_for_object(p_self);
	return reinterpret_cast<InitWithWindowRefIMP>(original_init_with_window_ref[hook_class])(p_self, p_cmd, p_window_ref);
}

bool install_hook(Class p_class, SEL p_selector, IMP p_replacement, IMP *r_original) {
	if (p_class == Nil) {
		return false;
	}
	Method method = class_getInstanceMethod(p_class, p_selector);
	if (method == nullptr) {
		return false;
	}
	*r_original = method_getImplementation(method);
	const char *types = method_getTypeEncoding(method);
	if (!class_addMethod(p_class, p_selector, p_replacement, types)) {
		method = class_getInstanceMethod(p_class, p_selector);
		method_setImplementation(method, p_replacement);
	}
	installed_hook_count.fetch_add(1, std::memory_order_relaxed);
	return true;
}

void install_class_hooks(Class p_class, HookClass p_hook_class) {
	install_hook(p_class, @selector(init), reinterpret_cast<IMP>(probe_init), &original_init[p_hook_class]);
	install_hook(p_class, @selector(initWithCoder:), reinterpret_cast<IMP>(probe_init_with_coder), &original_init_with_coder[p_hook_class]);
	install_hook(p_class, @selector(initWithContentRect:styleMask:backing:defer:), reinterpret_cast<IMP>(probe_init_with_content_rect), &original_init_with_content_rect[p_hook_class]);
	install_hook(p_class, @selector(initWithContentRect:styleMask:backing:defer:screen:), reinterpret_cast<IMP>(probe_init_with_content_rect_screen), &original_init_with_content_rect_screen[p_hook_class]);
	install_hook(p_class, NSSelectorFromString(@"initWithWindowRef:"), reinterpret_cast<IMP>(probe_init_with_window_ref), &original_init_with_window_ref[p_hook_class]);
}

} // namespace

extern "C" uint64_t godot_nswindow_probe_initializer_count() {
	return initializer_count.load(std::memory_order_relaxed);
}

extern "C" int godot_nswindow_probe_installed_hook_count() {
	return installed_hook_count.load(std::memory_order_relaxed);
}

__attribute__((constructor)) static void godot_nswindow_probe_startup() {
	const char *output_path = getenv("GODOT_NS_WINDOW_PROBE_OUTPUT");
	if (output_path != nullptr && output_path[0] != '\0') {
		int fd = open(output_path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600);
		if (fd >= 0) {
			output_fd = fd;
			owns_output_fd = true;
		}
	}

	const char *mode = getenv("GODOT_NS_WINDOW_PROBE_MODE");
	abort_on_initializer = mode != nullptr && strcmp(mode, "abort") == 0;
	backtrace_on_abort = env_truthy("GODOT_NS_WINDOW_PROBE_BACKTRACE", true);
	const char *exit_code = getenv("GODOT_NS_WINDOW_PROBE_EXIT_CODE");
	if (exit_code != nullptr && exit_code[0] != '\0') {
		char *end = nullptr;
		long parsed = strtol(exit_code, &end, 10);
		if (end != exit_code && *end == '\0' && parsed >= 1 && parsed <= 255) {
			abort_exit_code = static_cast<int>(parsed);
		}
	}

	@autoreleasepool {
		Class window_class = objc_getClass("NSWindow");
		panel_class = objc_getClass("NSPanel");

		// Install subclass hooks first so their saved IMPs cannot point back to
		// the replacement later installed on NSWindow.
		install_class_hooks(panel_class, HOOK_CLASS_PANEL);
		install_class_hooks(window_class, HOOK_CLASS_WINDOW);
	}

	char record[512];
	int length = snprintf(record, sizeof(record),
			"{\"event\":\"probe_ready\",\"pid\":%d,\"mode\":\"%s\",\"hooks\":%d,\"abort_exit_code\":%d}\n",
			getpid(), abort_on_initializer ? "abort" : "count", installed_hook_count.load(std::memory_order_relaxed), abort_exit_code);
	if (length > 0) {
		write_all(output_fd, record, static_cast<size_t>(length));
	}
}

__attribute__((destructor)) static void godot_nswindow_probe_shutdown() {
	char record[256];
	int length = snprintf(record, sizeof(record),
			"{\"event\":\"probe_summary\",\"pid\":%d,\"initializer_calls\":%llu,\"hooks\":%d}\n",
			getpid(), static_cast<unsigned long long>(initializer_count.load(std::memory_order_relaxed)), installed_hook_count.load(std::memory_order_relaxed));
	if (length > 0) {
		write_all(output_fd, record, static_cast<size_t>(length));
	}
	if (owns_output_fd) {
		close(output_fd);
	}
}
