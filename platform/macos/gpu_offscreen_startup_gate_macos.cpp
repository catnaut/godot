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

#include <cerrno>
#include <chrono>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>

std::mutex MacOSGPUOffscreenStartupGate::active_wave_mutex;
std::weak_ptr<MetalShaderCompileStartupWave> MacOSGPUOffscreenStartupGate::active_wave;

int MacOSGPUOffscreenStartupGate::_detach_lock_if_drained_locked() {
	if (submission_wave_open || outstanding_source_compiles != 0 || lock_fd < 0) {
		return -1;
	}

	const int fd = lock_fd;
	lock_fd = -1;
	lock_path = String();
	return fd;
}

void MacOSGPUOffscreenStartupGate::_wait_for_lease_timeout() {
	int fd = -1;
	{
		std::unique_lock<std::mutex> lock(mutex);
		const uint64_t generation = lease_generation;
		const bool released = lease_condition.wait_until(lock, lease_deadline, [this, generation]() {
			return lock_fd < 0 || lease_generation != generation;
		});
		if (!released && lock_fd >= 0 && lease_generation == generation) {
			fd = lock_fd;
			lock_fd = -1;
			lock_path = String();
			submission_wave_open = false;
			lease_timed_out = true;
		}
	}
	if (fd >= 0) {
		close(fd);
	}
}

void *MacOSGPUOffscreenStartupGate::_lease_thread_main(void *p_userdata) {
	MacOSGPUOffscreenStartupGate *gate = static_cast<MacOSGPUOffscreenStartupGate *>(p_userdata);
	gate->_wait_for_lease_timeout();
	return nullptr;
}

void MacOSGPUOffscreenStartupGate::_join_lease_thread() {
	pthread_t thread = {};
	{
		std::lock_guard<std::mutex> lock(mutex);
		if (!lease_thread_started) {
			return;
		}
		thread = lease_thread;
		lease_thread_started = false;
	}
	const int join_error = pthread_join(thread, nullptr);
	ERR_FAIL_COND_MSG(join_error != 0, "Failed to join the macOS GPU offscreen startup gate lease thread.");
}

bool MacOSGPUOffscreenStartupGate::_source_compile_started() {
	std::lock_guard<std::mutex> lock(mutex);
	if (!submission_wave_open || lock_fd < 0) {
		return false;
	}
	outstanding_source_compiles++;
	return true;
}

void MacOSGPUOffscreenStartupGate::_source_compile_completed() {
	int fd = -1;
	{
		std::lock_guard<std::mutex> lock(mutex);
		DEV_ASSERT(outstanding_source_compiles > 0);
		if (outstanding_source_compiles == 0) {
			return;
		}
		outstanding_source_compiles--;
		fd = _detach_lock_if_drained_locked();
	}
	if (fd >= 0) {
		close(fd);
		lease_condition.notify_all();
	}
}

Error MacOSGPUOffscreenStartupGate::acquire(const String &p_absolute_lock_path, uint64_t p_acquire_timeout_msec, uint64_t p_lease_timeout_msec) {
	if (!p_absolute_lock_path.begins_with("/")) {
		return ERR_INVALID_PARAMETER;
	}
	if (p_acquire_timeout_msec > uint64_t(INT64_MAX) || p_lease_timeout_msec == 0 || p_lease_timeout_msec > uint64_t(INT64_MAX)) {
		return ERR_INVALID_PARAMETER;
	}

	{
		std::lock_guard<std::mutex> lock(mutex);
		if (acquiring || lock_fd >= 0 || outstanding_source_compiles != 0) {
			return ERR_ALREADY_IN_USE;
		}
		acquiring = true;
		acquisition_cancelled = false;
	}
	struct AcquiringReset {
		std::mutex &mutex;
		bool &acquiring;
		~AcquiringReset() {
			std::lock_guard<std::mutex> lock(mutex);
			acquiring = false;
		}
	} acquiring_reset{ mutex, acquiring };

	_join_lease_thread();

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

	const std::chrono::steady_clock::time_point deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(p_acquire_timeout_msec);
	Error result = OK;
	while (true) {
		{
			std::lock_guard<std::mutex> lock(mutex);
			if (acquisition_cancelled) {
				result = ERR_CANT_ACQUIRE_RESOURCE;
				break;
			}
		}
		if (flock(fd, LOCK_EX | LOCK_NB) == 0) {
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
		if (std::chrono::steady_clock::now() >= deadline) {
			result = ERR_TIMEOUT;
			break;
		}
		std::this_thread::sleep_for(std::chrono::milliseconds(10));
	}

	if (result != OK) {
		close(fd);
		close(directory_fd);
		return result;
	}
	const std::chrono::steady_clock::time_point absolute_lease_deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(p_lease_timeout_msec);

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

	{
		std::lock_guard<std::mutex> lock(mutex);
		if (acquisition_cancelled) {
			close(fd);
			return ERR_CANT_ACQUIRE_RESOURCE;
		}
		lock_fd = fd;
		lock_path = p_absolute_lock_path;
		submission_wave_open = true;
		lease_timed_out = false;
		lease_deadline = absolute_lease_deadline;
		lease_generation++;
	}

	pthread_t thread = {};
	const int create_error = pthread_create(&thread, nullptr, _lease_thread_main, this);
	if (create_error != 0) {
		force_release();
		return ERR_CANT_CREATE;
	}
	{
		std::lock_guard<std::mutex> lock(mutex);
		lease_thread = thread;
		lease_thread_started = true;
	}
	return OK;
}

void MacOSGPUOffscreenStartupGate::close_submission_wave() {
	int fd = -1;
	{
		std::lock_guard<std::mutex> lock(mutex);
		submission_wave_open = false;
		fd = _detach_lock_if_drained_locked();
	}
	if (fd >= 0) {
		close(fd);
		lease_condition.notify_all();
	}
}

void MacOSGPUOffscreenStartupGate::force_release() {
	int fd = -1;
	{
		std::lock_guard<std::mutex> lock(mutex);
		if (acquiring) {
			acquisition_cancelled = true;
		}
		submission_wave_open = false;
		fd = lock_fd;
		lock_fd = -1;
		lock_path = String();
	}
	if (fd >= 0) {
		close(fd);
	}
	lease_condition.notify_all();
}

bool MacOSGPUOffscreenStartupGate::is_lock_held() const {
	std::lock_guard<std::mutex> lock(mutex);
	return lock_fd >= 0;
}

bool MacOSGPUOffscreenStartupGate::is_submission_wave_open() const {
	std::lock_guard<std::mutex> lock(mutex);
	return submission_wave_open;
}

bool MacOSGPUOffscreenStartupGate::did_lease_timeout() const {
	std::lock_guard<std::mutex> lock(mutex);
	return lease_timed_out;
}

uint32_t MacOSGPUOffscreenStartupGate::get_outstanding_source_compile_count() const {
	std::lock_guard<std::mutex> lock(mutex);
	return outstanding_source_compiles;
}

String MacOSGPUOffscreenStartupGate::get_lock_path() const {
	std::lock_guard<std::mutex> lock(mutex);
	return lock_path;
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
	_join_lease_thread();
}
