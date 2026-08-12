/**************************************************************************/
/*  gpu_offscreen_startup_gate_macos.h                                    */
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

#include "core/error/error_list.h"
#include "core/string/ustring.h"
#include "drivers/metal/metal_shader_compile_startup_wave.h"

#include <pthread.h>

#include <cstdint>
#include <memory>
#include <mutex>

class MacOSGPUOffscreenStartupGate final : public MetalShaderCompileStartupWave {
	struct LeaseState;
	struct LeaseThreadContext;
	std::shared_ptr<LeaseState> lease_state;
	pthread_t lease_thread = {};
	bool lease_thread_started = false;

	static std::mutex active_wave_mutex;
	static std::weak_ptr<MetalShaderCompileStartupWave> active_wave;

	static int _detach_lock_if_drained_locked(const std::shared_ptr<LeaseState> &p_state);
	static void _wait_for_lease_timeout(const std::shared_ptr<LeaseState> &p_state, uint64_t p_generation);
	static void *_lease_thread_main(void *p_userdata);
	Error _join_lease_thread();
	bool _source_compile_started() override;
	void _source_compile_completed() override;

public:
	MacOSGPUOffscreenStartupGate();

	Error acquire(const String &p_absolute_lock_path, uint64_t p_acquire_timeout_msec, uint64_t p_lease_timeout_msec);
	void close_submission_wave() override;
	void force_release();

	bool is_lock_held() const;
	bool is_submission_wave_open() const;
	bool is_waiting_for_lock() const;
	bool did_lease_timeout() const;
	uint32_t get_outstanding_source_compile_count() const;
	String get_lock_path() const;

	static void publish_active_wave(const std::shared_ptr<MacOSGPUOffscreenStartupGate> &p_gate);
	static std::shared_ptr<MetalShaderCompileStartupWave> get_active_wave();
	static void clear_active_wave(const std::shared_ptr<MacOSGPUOffscreenStartupGate> &p_gate);

	~MacOSGPUOffscreenStartupGate() override;
};
