/**************************************************************************/
/*  gpu_offscreen_startup_gate_macos.cpp                                  */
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

#include "gpu_offscreen_startup_gate_macos.h"

#include "core/error/error_macros.h"

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <memory>
#include <thread>

struct MacOSGPUOffscreenStartupGate::LeaseState {
	mutable std::mutex mutex;
	std::condition_variable condition;
	std::chrono::steady_clock::time_point deadline;
	int lock_fd = -1;
	uint32_t outstanding_source_compiles = 0;
	uint64_t generation = 0;
	bool submission_wave_open = false;
	bool acquiring = false;
	bool acquisition_cancelled = false;
	bool waiting_for_lock = false;
	bool lease_timed_out = false;
	String lock_path;
};

struct MacOSGPUOffscreenStartupGate::LeaseThreadContext {
	std::shared_ptr<LeaseState> state;
	uint64_t generation = 0;
};

std::mutex MacOSGPUOffscreenStartupGate::active_wave_mutex;
std::weak_ptr<MetalShaderCompileStartupWave> MacOSGPUOffscreenStartupGate::active_wave;

MacOSGPUOffscreenStartupGate::MacOSGPUOffscreenStartupGate() :
		lease_state(std::make_shared<LeaseState>()) {
}

int MacOSGPUOffscreenStartupGate::_detach_lock_if_drained_locked(const std::shared_ptr<LeaseState> &p_state) {
	if (p_state->submission_wave_open || p_state->outstanding_source_compiles != 0 || p_state->lock_fd < 0) {
		return -1;
	}

	const int fd = p_state->lock_fd;
	p_state->lock_fd = -1;
	p_state->lock_path = String();
	return fd;
}

void MacOSGPUOffscreenStartupGate::_wait_for_lease_timeout(const std::shared_ptr<LeaseState> &p_state, uint64_t p_generation) {
	int fd = -1;
	{
		std::unique_lock<std::mutex> lock(p_state->mutex);
		const bool released = p_state->condition.wait_until(lock, p_state->deadline, [p_state, p_generation]() {
			return p_state->lock_fd < 0 || p_state->generation != p_generation;
		});
		if (!released && p_state->lock_fd >= 0 && p_state->generation == p_generation) {
			fd = p_state->lock_fd;
			p_state->lock_fd = -1;
			p_state->lock_path = String();
			p_state->submission_wave_open = false;
			p_state->lease_timed_out = true;
		}
	}
	if (fd >= 0) {
		close(fd);
	}
}

void *MacOSGPUOffscreenStartupGate::_lease_thread_main(void *p_userdata) {
	std::unique_ptr<LeaseThreadContext> context(static_cast<LeaseThreadContext *>(p_userdata));
	_wait_for_lease_timeout(context->state, context->generation);
	return nullptr;
}

Error MacOSGPUOffscreenStartupGate::_join_lease_thread() {
	pthread_t thread = {};
	{
		std::lock_guard<std::mutex> lock(lease_state->mutex);
		if (!lease_thread_started) {
			return OK;
		}
		thread = lease_thread;
	}
	const int join_error = pthread_join(thread, nullptr);
	if (join_error != 0) {
		return ERR_CANT_ACQUIRE_RESOURCE;
	}
	{
		std::lock_guard<std::mutex> lock(lease_state->mutex);
		if (lease_thread_started && pthread_equal(lease_thread, thread)) {
			lease_thread = {};
			lease_thread_started = false;
		}
	}
	return OK;
}

bool MacOSGPUOffscreenStartupGate::_source_compile_started() {
	std::lock_guard<std::mutex> lock(lease_state->mutex);
	if (!lease_state->submission_wave_open || lease_state->lock_fd < 0) {
		return false;
	}
	lease_state->outstanding_source_compiles++;
	return true;
}

void MacOSGPUOffscreenStartupGate::_source_compile_completed() {
	int fd = -1;
	{
		std::lock_guard<std::mutex> lock(lease_state->mutex);
		DEV_ASSERT(lease_state->outstanding_source_compiles > 0);
		if (lease_state->outstanding_source_compiles == 0) {
			return;
		}
		lease_state->outstanding_source_compiles--;
		fd = _detach_lock_if_drained_locked(lease_state);
	}
	if (fd >= 0) {
		close(fd);
		lease_state->condition.notify_all();
	}
}

Error MacOSGPUOffscreenStartupGate::acquire(const String &p_absolute_lock_path, uint64_t p_acquire_timeout_msec, uint64_t p_lease_timeout_msec) {
	static constexpr uint64_t MAX_TIMEOUT_MSEC = 60 * 60 * 1000;
	if (!p_absolute_lock_path.begins_with("/")) {
		return ERR_INVALID_PARAMETER;
	}
	if (p_acquire_timeout_msec > MAX_TIMEOUT_MSEC || p_lease_timeout_msec == 0 || p_lease_timeout_msec > MAX_TIMEOUT_MSEC) {
		return ERR_INVALID_PARAMETER;
	}
	const std::chrono::steady_clock::time_point acquire_started_at = std::chrono::steady_clock::now();
	const std::chrono::milliseconds acquire_duration{ int64_t(p_acquire_timeout_msec) };
	if (acquire_duration > std::chrono::steady_clock::time_point::max() - acquire_started_at) {
		return ERR_INVALID_PARAMETER;
	}
	const std::chrono::steady_clock::time_point acquire_deadline = acquire_started_at + acquire_duration;
	const std::shared_ptr<LeaseState> state = lease_state;

	{
		std::lock_guard<std::mutex> lock(state->mutex);
		if (state->acquiring || state->lock_fd >= 0 || state->outstanding_source_compiles != 0) {
			return ERR_ALREADY_IN_USE;
		}
		state->acquiring = true;
		state->acquisition_cancelled = false;
		state->waiting_for_lock = false;
	}
	struct AcquiringReset {
		std::shared_ptr<LeaseState> state;
		~AcquiringReset() {
			std::lock_guard<std::mutex> lock(state->mutex);
			state->acquiring = false;
			state->waiting_for_lock = false;
		}
	} acquiring_reset{ state };

	const Error join_error = _join_lease_thread();
	if (join_error != OK) {
		return join_error;
	}

	const String directory_path = p_absolute_lock_path.get_base_dir();
	const String file_name = p_absolute_lock_path.get_file();
	if (file_name.is_empty() || file_name == "." || file_name == "..") {
		return ERR_INVALID_PARAMETER;
	}

	const CharString directory_utf8 = directory_path.utf8();
	const int directory_fd = open(directory_utf8.get_data(), O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
	if (directory_fd < 0) {
		return ERR_CANT_OPEN;
	}

	struct stat directory_status;
	if (fstat(directory_fd, &directory_status) != 0 || !S_ISDIR(directory_status.st_mode) || directory_status.st_uid != geteuid() || (directory_status.st_mode & 0777) != 0700) {
		close(directory_fd);
		return ERR_INVALID_DATA;
	}

	const CharString file_name_utf8 = file_name.utf8();
	const int fd = openat(directory_fd, file_name_utf8.get_data(), O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
	if (fd < 0) {
		close(directory_fd);
		return ERR_CANT_OPEN;
	}

	auto secure_file_status = [](const struct stat &p_status) {
		return S_ISREG(p_status.st_mode) && p_status.st_uid == geteuid() && p_status.st_nlink == 1 && (p_status.st_mode & 0777) == 0600;
	};
	struct stat status;
	if (fstat(fd, &status) != 0 || !secure_file_status(status)) {
		close(fd);
		close(directory_fd);
		return ERR_INVALID_DATA;
	}

	Error result = OK;
	while (true) {
		{
			std::lock_guard<std::mutex> lock(state->mutex);
			if (state->acquisition_cancelled) {
				result = ERR_CANT_ACQUIRE_RESOURCE;
				break;
			}
		}
		if (flock(fd, LOCK_EX | LOCK_NB) == 0) {
			std::lock_guard<std::mutex> lock(state->mutex);
			state->waiting_for_lock = false;
			break;
		}

		const int lock_error = errno;
		if (lock_error == EINTR) {
			continue;
		}
		if (lock_error != EWOULDBLOCK && lock_error != EAGAIN) {
			result = ERR_CANT_ACQUIRE_RESOURCE;
			break;
		}
		{
			std::lock_guard<std::mutex> lock(state->mutex);
			state->waiting_for_lock = true;
		}
		const std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now();
		if (now >= acquire_deadline) {
			result = ERR_TIMEOUT;
			break;
		}
		const std::chrono::steady_clock::duration remaining = acquire_deadline - now;
		const std::chrono::steady_clock::duration retry_delay = std::min(remaining, std::chrono::duration_cast<std::chrono::steady_clock::duration>(std::chrono::milliseconds(10)));
		std::this_thread::sleep_for(retry_delay);
	}

	if (result != OK) {
		close(fd);
		close(directory_fd);
		return result;
	}
	const std::chrono::steady_clock::time_point lease_started_at = std::chrono::steady_clock::now();
	const std::chrono::milliseconds lease_duration{ int64_t(p_lease_timeout_msec) };
	if (lease_duration > std::chrono::steady_clock::time_point::max() - lease_started_at) {
		close(fd);
		close(directory_fd);
		return ERR_INVALID_PARAMETER;
	}
	const std::chrono::steady_clock::time_point absolute_lease_deadline = lease_started_at + lease_duration;

	struct stat locked_status;
	struct stat path_status;
	struct stat current_directory_status;
	const bool lock_path_is_stable =
			fstat(fd, &locked_status) == 0 && secure_file_status(locked_status) &&
			fstatat(directory_fd, file_name_utf8.get_data(), &path_status, AT_SYMLINK_NOFOLLOW) == 0 && secure_file_status(path_status) &&
			locked_status.st_dev == path_status.st_dev && locked_status.st_ino == path_status.st_ino &&
			lstat(directory_utf8.get_data(), &current_directory_status) == 0 && S_ISDIR(current_directory_status.st_mode) &&
			current_directory_status.st_uid == geteuid() && (current_directory_status.st_mode & 0777) == 0700 &&
			current_directory_status.st_dev == directory_status.st_dev && current_directory_status.st_ino == directory_status.st_ino;
	close(directory_fd);
	if (!lock_path_is_stable) {
		close(fd);
		return ERR_INVALID_DATA;
	}

	uint64_t generation = 0;
	{
		std::lock_guard<std::mutex> lock(state->mutex);
		if (state->acquisition_cancelled) {
			close(fd);
			return ERR_CANT_ACQUIRE_RESOURCE;
		}
		state->lock_fd = fd;
		state->lock_path = p_absolute_lock_path;
		state->submission_wave_open = true;
		state->lease_timed_out = false;
		state->deadline = absolute_lease_deadline;
		generation = ++state->generation;
	}

	LeaseThreadContext *context = new LeaseThreadContext{ state, generation };
	pthread_t thread = {};
	const int create_error = pthread_create(&thread, nullptr, _lease_thread_main, context);
	if (create_error != 0) {
		delete context;
		force_release();
		return ERR_CANT_CREATE;
	}
	{
		std::lock_guard<std::mutex> lock(state->mutex);
		lease_thread = thread;
		lease_thread_started = true;
	}
	return OK;
}

void MacOSGPUOffscreenStartupGate::close_submission_wave() {
	int fd = -1;
	{
		std::lock_guard<std::mutex> lock(lease_state->mutex);
		lease_state->submission_wave_open = false;
		fd = _detach_lock_if_drained_locked(lease_state);
	}
	if (fd >= 0) {
		close(fd);
		lease_state->condition.notify_all();
	}
}

void MacOSGPUOffscreenStartupGate::force_release() {
	int fd = -1;
	{
		std::lock_guard<std::mutex> lock(lease_state->mutex);
		if (lease_state->acquiring) {
			lease_state->acquisition_cancelled = true;
		}
		lease_state->submission_wave_open = false;
		fd = lease_state->lock_fd;
		lease_state->lock_fd = -1;
		lease_state->lock_path = String();
	}
	if (fd >= 0) {
		close(fd);
	}
	lease_state->condition.notify_all();
}

bool MacOSGPUOffscreenStartupGate::is_lock_held() const {
	std::lock_guard<std::mutex> lock(lease_state->mutex);
	return lease_state->lock_fd >= 0;
}

bool MacOSGPUOffscreenStartupGate::is_submission_wave_open() const {
	std::lock_guard<std::mutex> lock(lease_state->mutex);
	return lease_state->submission_wave_open;
}

bool MacOSGPUOffscreenStartupGate::is_waiting_for_lock() const {
	std::lock_guard<std::mutex> lock(lease_state->mutex);
	return lease_state->waiting_for_lock;
}

bool MacOSGPUOffscreenStartupGate::did_lease_timeout() const {
	std::lock_guard<std::mutex> lock(lease_state->mutex);
	return lease_state->lease_timed_out;
}

uint32_t MacOSGPUOffscreenStartupGate::get_outstanding_source_compile_count() const {
	std::lock_guard<std::mutex> lock(lease_state->mutex);
	return lease_state->outstanding_source_compiles;
}

String MacOSGPUOffscreenStartupGate::get_lock_path() const {
	std::lock_guard<std::mutex> lock(lease_state->mutex);
	return lease_state->lock_path;
}

void MacOSGPUOffscreenStartupGate::publish_active_wave(const std::shared_ptr<MacOSGPUOffscreenStartupGate> &p_gate) {
	std::lock_guard<std::mutex> lock(active_wave_mutex);
	active_wave = p_gate;
}

std::shared_ptr<MetalShaderCompileStartupWave> MacOSGPUOffscreenStartupGate::get_active_wave() {
	std::lock_guard<std::mutex> lock(active_wave_mutex);
	return active_wave.lock();
}

void MacOSGPUOffscreenStartupGate::clear_active_wave(const std::shared_ptr<MacOSGPUOffscreenStartupGate> &p_gate) {
	std::lock_guard<std::mutex> lock(active_wave_mutex);
	std::shared_ptr<MetalShaderCompileStartupWave> active = active_wave.lock();
	if (active == p_gate) {
		active_wave.reset();
	}
}

MacOSGPUOffscreenStartupGate::~MacOSGPUOffscreenStartupGate() {
	force_release();
	const Error join_error = _join_lease_thread();
	if (join_error != OK) {
		ERR_PRINT("Failed to join the macOS GPU offscreen startup gate lease thread during destruction.");
	}
}
