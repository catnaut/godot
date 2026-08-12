/**************************************************************************/
/*  gpu_offscreen_cli_macos.h                                             */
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

#include "core/string/ustring.h"

#include <cstring>

class MacOSGPUOffscreenCLI {
public:
	static bool has_option_value(const char *p_value) {
		return p_value != nullptr && p_value[0] != '\0' && p_value[0] != '-' && strcmp(p_value, "++") != 0;
	}

	static bool has_option_value(const String &p_value) {
		return !p_value.is_empty() && !p_value.begins_with("-") && p_value != "++";
	}
};

struct MacOSGPUOffscreenStartupGateOptions {
	static constexpr uint64_t DEFAULT_TIMEOUT_MSEC = 60000;
	static constexpr int64_t MAX_TIMEOUT_SECONDS = 3600;

	String path;
	uint64_t timeout_msec = DEFAULT_TIMEOUT_MSEC;
	bool timeout_explicit = false;

	void reset() {
		path = String();
		timeout_msec = DEFAULT_TIMEOUT_MSEC;
		timeout_explicit = false;
	}
};
