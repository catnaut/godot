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

TEST_FORCE_LINK(test_gpu_offscreen_startup_gate_macos)

#if defined(MACOS_ENABLED) && defined(METAL_ENABLED)

#include "core/io/dir_access.h"
#include "core/os/os.h"
#include "platform/macos/gpu_offscreen_startup_gate_macos.h"

#include <sys/stat.h>

namespace TestMacOSGPUOffscreenStartupGate {

static String prepare_private_directory(const String &p_name) {
	const String directory_path = TestUtils::get_temp_path(p_name);
	DirAccess::make_dir_recursive_absolute(directory_path);
	const CharString directory_utf8 = directory_path.utf8();
	chmod(directory_utf8.get_data(), 0700);
	return directory_path;
}

TEST_CASE("[macOS][Metal] GPU offscreen startup gate drains its source compile wave") {
	const String directory_path = prepare_private_directory("gpu_offscreen_startup_gate_wave");
	const String lock_path = directory_path.path_join("gate.lock");
	DirAccess::remove_absolute(lock_path);

	std::shared_ptr<MacOSGPUOffscreenStartupGate> gate = std::make_shared<MacOSGPUOffscreenStartupGate>();
	REQUIRE(gate->acquire(lock_path, 0, 5000) == OK);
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
	operation->finish();
	std::shared_ptr<MacOSGPUOffscreenStartupGate> surviving_gate = weak_gate.lock();
	REQUIRE(surviving_gate != nullptr);
	CHECK(surviving_gate->get_outstanding_source_compile_count() == 0);
	surviving_gate.reset();
	operation.reset();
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
