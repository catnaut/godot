/**************************************************************************/
/*  test_gpu_offscreen_startup_gate_macos.cpp                             */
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
#include "tests/test_utils.h"

TEST_FORCE_LINK(test_gpu_offscreen_startup_gate_macos)

#if defined(MACOS_ENABLED) && defined(METAL_ENABLED)

#include "core/io/dir_access.h"
#include "core/os/os.h"
#include "platform/macos/gpu_offscreen_startup_gate_macos.h"

#include <fcntl.h>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>

namespace TestMacOSGPUOffscreenStartupGate {

static String prepare_private_directory(const String &p_name) {
	const String directory_path = TestUtils::get_temp_path(p_name);
	DirAccess::make_dir_recursive_absolute(directory_path);
	const CharString directory_utf8 = directory_path.utf8();
	chmod(directory_utf8.get_data(), 0700);
	return directory_path;
}

static bool wait_until_gate_is_contending(const std::shared_ptr<MacOSGPUOffscreenStartupGate> &p_gate) {
	for (int i = 0; i < 1000; i++) {
		if (p_gate->is_waiting_for_lock()) {
			return true;
		}
		OS::get_singleton()->delay_usec(1000);
	}
	return false;
}

TEST_CASE("[macOS][Metal] GPU offscreen startup gate drains its source compile wave") {
	const String directory_path = prepare_private_directory("gpu_offscreen_startup_gate_wave");
	const String lock_path = directory_path.path_join("gate.lock");
	DirAccess::remove_absolute(lock_path);

	std::shared_ptr<MacOSGPUOffscreenStartupGate> gate = std::make_shared<MacOSGPUOffscreenStartupGate>();
	REQUIRE(gate->acquire(lock_path, 0, 5000) == OK);
	CHECK(gate->acquire(lock_path, 0, 5000) == ERR_ALREADY_IN_USE);
	CHECK(gate->is_lock_held());
	CHECK(gate->is_submission_wave_open());

	std::shared_ptr<MetalShaderCompileStartupWave::Operation> operation = gate->begin_source_compile();
	REQUIRE(operation != nullptr);
	CHECK(gate->get_outstanding_source_compile_count() == 1);

	gate->close_submission_wave();
	CHECK(gate->is_lock_held());
	CHECK_FALSE(gate->is_submission_wave_open());
	CHECK(gate->begin_source_compile() == nullptr);

	operation->finish();
	operation->finish();
	CHECK(gate->get_outstanding_source_compile_count() == 0);
	CHECK_FALSE(gate->is_lock_held());

	DirAccess::remove_absolute(lock_path);
	DirAccess::remove_absolute(directory_path);
}

TEST_CASE("[macOS][Metal] GPU offscreen startup gate times out and can be reacquired") {
	const String directory_path = prepare_private_directory("gpu_offscreen_startup_gate_competition");
	const String lock_path = directory_path.path_join("gate.lock");
	DirAccess::remove_absolute(lock_path);

	std::shared_ptr<MacOSGPUOffscreenStartupGate> first = std::make_shared<MacOSGPUOffscreenStartupGate>();
	std::shared_ptr<MacOSGPUOffscreenStartupGate> second = std::make_shared<MacOSGPUOffscreenStartupGate>();
	REQUIRE(first->acquire(lock_path, 0, 5000) == OK);
	CHECK(second->acquire(lock_path, 0, 5000) == ERR_TIMEOUT);

	first->force_release();
	REQUIRE(second->acquire(lock_path, 0, 5000) == OK);
	second->close_submission_wave();
	CHECK_FALSE(second->is_lock_held());

	DirAccess::remove_absolute(lock_path);
	DirAccess::remove_absolute(directory_path);
}

TEST_CASE("[macOS][Metal] GPU offscreen startup gate force release cancels a contending acquire") {
	const String directory_path = prepare_private_directory("gpu_offscreen_startup_gate_cancel_acquire");
	const String lock_path = directory_path.path_join("gate.lock");
	DirAccess::remove_absolute(lock_path);

	std::shared_ptr<MacOSGPUOffscreenStartupGate> holder = std::make_shared<MacOSGPUOffscreenStartupGate>();
	std::shared_ptr<MacOSGPUOffscreenStartupGate> contender = std::make_shared<MacOSGPUOffscreenStartupGate>();
	REQUIRE(holder->acquire(lock_path, 0, 5000) == OK);
	Error contender_result = OK;
	std::thread contender_thread([&]() {
		contender_result = contender->acquire(lock_path, 2000, 5000);
	});
	const bool observed_contention = wait_until_gate_is_contending(contender);
	CHECK(contender->acquire(lock_path, 0, 5000) == ERR_ALREADY_IN_USE);
	contender->force_release();
	contender_thread.join();
	CHECK(observed_contention);
	CHECK(contender_result == ERR_CANT_ACQUIRE_RESOURCE);
	holder->force_release();

	DirAccess::remove_absolute(lock_path);
	DirAccess::remove_absolute(directory_path);
}

TEST_CASE("[macOS][Metal] GPU offscreen startup gate rejects a replaced lock inode after flock") {
	const String directory_path = prepare_private_directory("gpu_offscreen_startup_gate_replaced_inode");
	const String lock_path = directory_path.path_join("gate.lock");
	DirAccess::remove_absolute(lock_path);

	std::shared_ptr<MacOSGPUOffscreenStartupGate> holder = std::make_shared<MacOSGPUOffscreenStartupGate>();
	std::shared_ptr<MacOSGPUOffscreenStartupGate> contender = std::make_shared<MacOSGPUOffscreenStartupGate>();
	REQUIRE(holder->acquire(lock_path, 0, 5000) == OK);
	Error contender_result = OK;
	std::thread contender_thread([&]() {
		contender_result = contender->acquire(lock_path, 2000, 5000);
	});
	const bool observed_contention = wait_until_gate_is_contending(contender);
	bool removed_original = false;
	bool created_replacement = false;
	if (observed_contention) {
		removed_original = DirAccess::remove_absolute(lock_path) == OK;
		if (removed_original) {
			const CharString lock_path_utf8 = lock_path.utf8();
			const int replacement_fd = open(lock_path_utf8.get_data(), O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
			created_replacement = replacement_fd >= 0;
			if (replacement_fd >= 0) {
				close(replacement_fd);
			}
		}
	}
	holder->force_release();
	contender_thread.join();
	CHECK(observed_contention);
	CHECK(removed_original);
	CHECK(created_replacement);
	CHECK(contender_result == ERR_INVALID_DATA);

	DirAccess::remove_absolute(lock_path);
	DirAccess::remove_absolute(directory_path);
}

TEST_CASE("[macOS][Metal] GPU offscreen startup gate lease expires without invalidating source compile state") {
	const String directory_path = prepare_private_directory("gpu_offscreen_startup_gate_lease");
	const String lock_path = directory_path.path_join("gate.lock");
	DirAccess::remove_absolute(lock_path);

	std::shared_ptr<MacOSGPUOffscreenStartupGate> gate = std::make_shared<MacOSGPUOffscreenStartupGate>();
	REQUIRE(gate->acquire(lock_path, 0, 20) == OK);
	std::shared_ptr<MetalShaderCompileStartupWave::Operation> operation = gate->begin_source_compile();
	REQUIRE(operation != nullptr);
	OS::get_singleton()->delay_usec(100000);
	CHECK_FALSE(gate->is_lock_held());
	CHECK(gate->did_lease_timeout());
	CHECK(gate->get_outstanding_source_compile_count() == 1);

	operation->finish();
	CHECK(gate->get_outstanding_source_compile_count() == 0);
	DirAccess::remove_absolute(lock_path);
	DirAccess::remove_absolute(directory_path);
}

TEST_CASE("[macOS][Metal] GPU offscreen startup gate survives cleanup until a late source compile completion") {
	const String directory_path = prepare_private_directory("gpu_offscreen_startup_gate_late_completion");
	const String lock_path = directory_path.path_join("gate.lock");
	DirAccess::remove_absolute(lock_path);

	std::shared_ptr<MetalShaderCompileStartupWave::Operation> operation;
	std::weak_ptr<MacOSGPUOffscreenStartupGate> weak_gate;
	{
		std::shared_ptr<MacOSGPUOffscreenStartupGate> gate = std::make_shared<MacOSGPUOffscreenStartupGate>();
		REQUIRE(gate->acquire(lock_path, 0, 5000) == OK);
		operation = gate->begin_source_compile();
		REQUIRE(operation != nullptr);
		MacOSGPUOffscreenStartupGate::publish_active_wave(gate);
		MacOSGPUOffscreenStartupGate::clear_active_wave(gate);
		gate->force_release();
		weak_gate = gate;
		gate.reset();
	}

	CHECK_FALSE(weak_gate.expired());
	std::shared_ptr<MacOSGPUOffscreenStartupGate> surviving_gate = weak_gate.lock();
	REQUIRE(surviving_gate != nullptr);
	CHECK(surviving_gate->get_outstanding_source_compile_count() == 1);
	surviving_gate.reset();
	const uint64_t completion_started_at = OS::get_singleton()->get_ticks_usec();
	std::thread completion_thread([operation = std::move(operation)]() mutable {
		operation->finish();
		operation.reset();
	});
	completion_thread.join();
	CHECK(OS::get_singleton()->get_ticks_usec() - completion_started_at < 1000000);
	CHECK(weak_gate.expired());

	DirAccess::remove_absolute(lock_path);
	DirAccess::remove_absolute(directory_path);
}

TEST_CASE("[macOS][Metal] GPU offscreen startup gate rejects unsafe paths") {
	std::shared_ptr<MacOSGPUOffscreenStartupGate> gate = std::make_shared<MacOSGPUOffscreenStartupGate>();
	CHECK(gate->acquire("relative.lock", 0, 5000) == ERR_INVALID_PARAMETER);
	CHECK(gate->acquire(TestUtils::get_temp_path("."), 0, 5000) != OK);
}

TEST_CASE("[macOS][Metal] GPU offscreen startup gate active wave registry is explicit") {
	std::shared_ptr<MacOSGPUOffscreenStartupGate> gate = std::make_shared<MacOSGPUOffscreenStartupGate>();
	MacOSGPUOffscreenStartupGate::publish_active_wave(gate);
	CHECK(MacOSGPUOffscreenStartupGate::get_active_wave() == gate);
	MacOSGPUOffscreenStartupGate::clear_active_wave(gate);
	CHECK(MacOSGPUOffscreenStartupGate::get_active_wave() == nullptr);
}

} // namespace TestMacOSGPUOffscreenStartupGate

#endif // MACOS_ENABLED && METAL_ENABLED
