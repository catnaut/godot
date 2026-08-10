/**************************************************************************/
/*  metal_shader_compile_startup_wave.h                                   */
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

#include <atomic>
#include <cstdint>
#include <memory>

// Optional coordination seam for a bounded startup wave of asynchronous Metal
// source-library compilations. Ordinary Metal drivers never receive a wave.
class MetalShaderCompileStartupWave : public std::enable_shared_from_this<MetalShaderCompileStartupWave> {
public:
	class Operation {
		std::shared_ptr<MetalShaderCompileStartupWave> wave;
		std::atomic_bool finished = false;

		explicit Operation(const std::shared_ptr<MetalShaderCompileStartupWave> &p_wave) :
				wave(p_wave) {
		}

		friend class MetalShaderCompileStartupWave;

	public:
		~Operation() {
			finish();
		}

		void finish() {
			if (finished.exchange(true, std::memory_order_acq_rel)) {
				return;
			}
			wave->_source_compile_completed();
		}
	};

	virtual ~MetalShaderCompileStartupWave() = default;

	std::shared_ptr<Operation> begin_source_compile() {
		if (!_source_compile_started()) {
			return nullptr;
		}
		return std::shared_ptr<Operation>(new Operation(shared_from_this()));
	}

	virtual void close_submission_wave() = 0;

protected:
	virtual bool _source_compile_started() = 0;
	virtual void _source_compile_completed() = 0;
};
