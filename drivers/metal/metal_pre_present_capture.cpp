/**************************************************************************/
/*  metal_pre_present_capture.cpp                                         */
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

#include "metal_pre_present_capture.h"

#if defined(DEV_ENABLED) && defined(MACOS_ENABLED) && defined(METAL_ENABLED)

#include "core/crypto/crypto_core.h"
#include "core/io/dir_access.h"
#include "core/io/file_access.h"
#include "core/io/json.h"
#include "core/os/os.h"
#include "core/templates/safe_refcount.h"
#include "drivers/metal/metal3_objects.h"

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <map>
#include <mutex>

namespace {

constexpr uint32_t CAPTURE_SCHEMA_VERSION = 1;
constexpr uint64_t MAX_CAPTURE_COUNT = 256;
constexpr uint64_t STAGING_ROW_ALIGNMENT = 256;
constexpr uint64_t SHUTDOWN_WAIT_MSEC = 30000;
static SafeNumeric<uint64_t> capture_temp_file_counter;

struct CaptureFrameResult {
	uint64_t present_sequence = 0;
	String raw_path;
	String metadata_path;
	String raw_sha256;
	uint64_t width = 0;
	uint64_t height = 0;
	uint64_t bytes_per_row = 0;
	uint64_t tight_bytes_per_row = 0;
	uint64_t staging_bytes_per_row = 0;
	String pixel_format;
	uint64_t pixel_format_value = 0;
	String rd_format;
	String component_type;
	uint32_t component_bits = 0;
	String channel_order;
	String orientation = "top_to_bottom";
	String color_space;
	bool hdr_enabled = false;
	double hdr_reference_luminance_nits = 0.0;
	double hdr_linear_luminance_scale = 0.0;
	double hdr_max_luminance_nits = 0.0;
	double hdr_max_linear_output_value = 0.0;
	int32_t pre_rotation_degrees = 0;
	String stage = "after_final_blit_before_present";
	bool completed = false;
	String status = "scheduled";
	String command_buffer_status = "not_completed";
	String failure;

	Dictionary to_dictionary() const {
		Dictionary result;
		result["present_sequence"] = static_cast<int64_t>(present_sequence);
		result["raw_path"] = raw_path;
		result["metadata_path"] = metadata_path;
		result["raw_sha256"] = raw_sha256;
		result["width"] = static_cast<int64_t>(width);
		result["height"] = static_cast<int64_t>(height);
		result["bytes_per_row"] = static_cast<int64_t>(bytes_per_row);
		result["tight_bytes_per_row"] = static_cast<int64_t>(tight_bytes_per_row);
		result["staging_bytes_per_row"] = static_cast<int64_t>(staging_bytes_per_row);
		result["pixel_format"] = pixel_format;
		result["pixel_format_value"] = static_cast<int64_t>(pixel_format_value);
		result["rd_format"] = rd_format;
		result["component_type"] = component_type;
		result["component_bits"] = static_cast<int64_t>(component_bits);
		result["channel_order"] = channel_order;
		result["orientation"] = orientation;
		result["color_space"] = color_space;
		result["hdr_enabled"] = hdr_enabled;
		result["hdr_reference_luminance_nits"] = hdr_reference_luminance_nits;
		result["hdr_linear_luminance_scale"] = hdr_linear_luminance_scale;
		result["hdr_max_luminance_nits"] = hdr_max_luminance_nits;
		result["hdr_max_linear_output_value"] = hdr_max_linear_output_value;
		result["pre_rotation_degrees"] = pre_rotation_degrees;
		result["stage"] = stage;
		result["completed"] = completed;
		result["status"] = status;
		result["command_buffer_status"] = command_buffer_status;
		if (!failure.is_empty()) {
			result["failure"] = failure;
		}
		return result;
	}
};

static Error write_buffer_atomic(const String &p_path, const uint8_t *p_data, uint64_t p_size) {
	const String temporary_path = vformat("%s.%d.%d.%d.tmp", p_path, OS::get_singleton()->get_process_id(), OS::get_singleton()->get_ticks_usec(), capture_temp_file_counter.increment());
	Error error = OK;
	Ref<FileAccess> file = FileAccess::open(temporary_path, FileAccess::WRITE, &error);
	if (error != OK || file.is_null()) {
		return error != OK ? error : ERR_CANT_CREATE;
	}

	const bool write_succeeded = p_size == 0 || file->store_buffer(p_data, p_size);
	file->flush();
	const Error write_error = file->get_error();
	file->close();
	if (!write_succeeded || write_error != OK) {
		DirAccess::remove_absolute(temporary_path);
		return write_error != OK ? write_error : ERR_FILE_CANT_WRITE;
	}

	bool temporary_file_valid = false;
	Error read_error = OK;
	Ref<FileAccess> read_file = FileAccess::open(temporary_path, FileAccess::READ, &read_error);
	if (read_error == OK && read_file.is_valid()) {
		temporary_file_valid = read_file->get_length() == p_size;
		if (temporary_file_valid && p_size > 0) {
			read_file->seek(p_size - 1);
			uint8_t last_byte = 0;
			temporary_file_valid = read_file->get_buffer(&last_byte, 1) == 1 && last_byte == p_data[p_size - 1];
		}
	}
	read_file.unref();
	if (!temporary_file_valid) {
		DirAccess::remove_absolute(temporary_path);
		return ERR_FILE_CANT_WRITE;
	}

	error = DirAccess::rename_absolute(temporary_path, p_path);
	if (error != OK) {
		DirAccess::remove_absolute(temporary_path);
	}
	return error;
}

static Error write_text_atomic(const String &p_path, const String &p_text) {
	const CharString utf8 = p_text.utf8();
	return write_buffer_atomic(p_path, reinterpret_cast<const uint8_t *>(utf8.get_data()), utf8.length());
}

static bool parse_positive_u64(const String &p_value, uint64_t p_maximum, uint64_t &r_value) {
	if (!p_value.is_valid_int()) {
		return false;
	}
	const int64_t parsed = p_value.to_int();
	if (parsed <= 0 || static_cast<uint64_t>(parsed) > p_maximum) {
		return false;
	}
	r_value = static_cast<uint64_t>(parsed);
	return true;
}

static String command_buffer_status_name(MTL::CommandBufferStatus p_status) {
	switch (p_status) {
		case MTL::CommandBufferStatusNotEnqueued:
			return "not_enqueued";
		case MTL::CommandBufferStatusEnqueued:
			return "enqueued";
		case MTL::CommandBufferStatusCommitted:
			return "committed";
		case MTL::CommandBufferStatusScheduled:
			return "scheduled";
		case MTL::CommandBufferStatusCompleted:
			return "completed";
		case MTL::CommandBufferStatusError:
			return "error";
	}
	return "unknown";
}

} // namespace

struct MetalPrePresentCapture::State {
	MTL::Device *device = nullptr;
	String output_directory;
	String manifest_path;
	String arm_file;
	uint64_t configured_start_sequence = 1;
	uint64_t requested_count = 0;
	uint64_t next_present_sequence = 1;
	uint64_t armed_at_present_sequence = 0;
	uint64_t selected_count = 0;
	uint64_t pending_count = 0;
	bool shutdown_called = false;
	bool accept_completions = true;
	bool shutdown_timed_out = false;
	std::map<uint64_t, CaptureFrameResult> frames;
	std::mutex mutex;
	std::condition_variable condition;

	Dictionary manifest_dictionary_locked() const {
		Array frame_array;
		bool frames_completed = frames.size() == requested_count;
		for (const std::pair<const uint64_t, CaptureFrameResult> &entry : frames) {
			frame_array.push_back(entry.second.to_dictionary());
			frames_completed = frames_completed && entry.second.completed;
		}

		const bool capture_complete = frames_completed && pending_count == 0 && !shutdown_timed_out;
		String status;
		if (capture_complete) {
			status = "completed";
		} else if (shutdown_timed_out) {
			status = "failed_shutdown_timeout";
		} else if (shutdown_called && frames.size() < requested_count) {
			status = "incomplete_missing_frames";
		} else if (!arm_file.is_empty() && armed_at_present_sequence == 0) {
			status = "waiting_for_arm_file";
		} else {
			status = "capturing";
		}

		Dictionary manifest;
		manifest["schema_version"] = static_cast<int64_t>(CAPTURE_SCHEMA_VERSION);
		manifest["source"] = "cametal_drawable_pre_present";
		manifest["capture_source"] = "cametal_drawable_pre_present";
		manifest["api"] = "CAMetalDrawable";
		manifest["capture_complete"] = capture_complete;
		manifest["status"] = status;
		manifest["configured_start_sequence"] = static_cast<int64_t>(configured_start_sequence);
		manifest["requested_count"] = static_cast<int64_t>(requested_count);
		manifest["arm_file"] = arm_file;
		manifest["armed_at_present_sequence"] = static_cast<int64_t>(armed_at_present_sequence);
		manifest["selected_count"] = static_cast<int64_t>(selected_count);
		manifest["pending_count"] = static_cast<int64_t>(pending_count);
		manifest["frames"] = frame_array;
		return manifest;
	}

	Error write_manifest_locked() const {
		return write_text_atomic(manifest_path, JSON::stringify(manifest_dictionary_locked(), "\t", true, true) + "\n");
	}

	void finish_frame(CaptureFrameResult p_frame) {
		std::lock_guard<std::mutex> lock(mutex);
		if (pending_count > 0) {
			pending_count--;
		}
		if (accept_completions) {
			frames[p_frame.present_sequence] = std::move(p_frame);
			const Error manifest_error = write_manifest_locked();
			if (manifest_error != OK) {
				ERR_PRINT(vformat("Metal pre-present capture could not update manifest '%s' (error %d).", manifest_path, manifest_error));
			}
		}
		condition.notify_all();
	}

	bool reserve_frame(CaptureFrameResult &r_frame) {
		std::lock_guard<std::mutex> lock(mutex);
		const uint64_t present_sequence = next_present_sequence++;
		if (shutdown_called || selected_count >= requested_count) {
			return false;
		}

		uint64_t effective_start_sequence = configured_start_sequence;
		if (!arm_file.is_empty()) {
			if (armed_at_present_sequence == 0) {
				if (!FileAccess::exists(arm_file)) {
					return false;
				}
				armed_at_present_sequence = present_sequence;
			}
			effective_start_sequence = armed_at_present_sequence;
		}

		if (present_sequence < effective_start_sequence || present_sequence >= effective_start_sequence + requested_count) {
			return false;
		}

		selected_count++;
		r_frame.present_sequence = present_sequence;
		const String stem = vformat("frame_%06d", static_cast<int64_t>(present_sequence));
		r_frame.raw_path = stem + ".raw";
		r_frame.metadata_path = stem + ".json";
		frames[present_sequence] = r_frame;
		return true;
	}

	void fail_reserved_frame(CaptureFrameResult p_frame, const String &p_failure) {
		p_frame.status = "failed";
		p_frame.failure = p_failure;
		p_frame.completed = false;
		p_frame.command_buffer_status = "not_submitted";

		Dictionary sidecar;
		sidecar["schema_version"] = static_cast<int64_t>(CAPTURE_SCHEMA_VERSION);
		sidecar["source"] = "cametal_drawable_pre_present";
		sidecar["capture_source"] = "cametal_drawable_pre_present";
		sidecar["api"] = "CAMetalDrawable";
		sidecar["frame"] = p_frame.to_dictionary();
		write_text_atomic(output_directory.path_join(p_frame.metadata_path), JSON::stringify(sidecar, "\t", true, true) + "\n");

		std::lock_guard<std::mutex> lock(mutex);
		frames[p_frame.present_sequence] = std::move(p_frame);
		write_manifest_locked();
	}
};

MetalPrePresentCapture::MetalPrePresentCapture(std::shared_ptr<State> p_state) :
		state(std::move(p_state)) {
}

std::shared_ptr<MetalPrePresentCapture> MetalPrePresentCapture::create_from_environment(MTL::Device *p_device) {
	OS *os = OS::get_singleton();
	if (os == nullptr || os->get_environment("GODOT_MTL_PRE_PRESENT_CAPTURE") != "1") {
		return {};
	}

	const String output_directory = os->get_environment("GODOT_MTL_PRE_PRESENT_CAPTURE_DIR").simplify_path();
	if (output_directory.is_empty() || !output_directory.is_absolute_path()) {
		ERR_PRINT("GODOT_MTL_PRE_PRESENT_CAPTURE_DIR must be an absolute path; pre-present capture is disabled.");
		return {};
	}

	uint64_t requested_count = 0;
	const String count_value = os->get_environment("GODOT_MTL_PRE_PRESENT_CAPTURE_COUNT");
	if (!parse_positive_u64(count_value, MAX_CAPTURE_COUNT, requested_count)) {
		ERR_PRINT(vformat("GODOT_MTL_PRE_PRESENT_CAPTURE_COUNT must be in [1, %d]; pre-present capture is disabled.", MAX_CAPTURE_COUNT));
		return {};
	}

	uint64_t configured_start_sequence = 1;
	const String start_value = os->get_environment("GODOT_MTL_PRE_PRESENT_CAPTURE_START_SEQUENCE");
	if (!start_value.is_empty() && !parse_positive_u64(start_value, INT64_MAX, configured_start_sequence)) {
		ERR_PRINT("GODOT_MTL_PRE_PRESENT_CAPTURE_START_SEQUENCE must be a positive integer; pre-present capture is disabled.");
		return {};
	}

	const String arm_file = os->get_environment("GODOT_MTL_PRE_PRESENT_CAPTURE_ARM_FILE").simplify_path();
	if (!arm_file.is_empty() && !arm_file.is_absolute_path()) {
		ERR_PRINT("GODOT_MTL_PRE_PRESENT_CAPTURE_ARM_FILE must be an absolute path; pre-present capture is disabled.");
		return {};
	}

	const Error directory_error = DirAccess::make_dir_recursive_absolute(output_directory);
	if (directory_error != OK) {
		ERR_PRINT(vformat("Metal pre-present capture could not create '%s' (error %d); capture is disabled.", output_directory, directory_error));
		return {};
	}

	std::shared_ptr<State> capture_state = std::make_shared<State>();
	capture_state->device = p_device;
	capture_state->output_directory = output_directory;
	capture_state->manifest_path = output_directory.path_join("capture_manifest.json");
	capture_state->arm_file = arm_file;
	capture_state->configured_start_sequence = configured_start_sequence;
	capture_state->requested_count = requested_count;
	if (capture_state->write_manifest_locked() != OK) {
		ERR_PRINT(vformat("Metal pre-present capture could not write '%s'; capture is disabled.", capture_state->manifest_path));
		return {};
	}

	print_verbose(vformat("Metal pre-present drawable capture enabled: dir=%s count=%d start=%d arm_file=%s",
			output_directory, requested_count, configured_start_sequence, arm_file));
	return std::shared_ptr<MetalPrePresentCapture>(new MetalPrePresentCapture(std::move(capture_state)));
}

void MetalPrePresentCapture::capture(MTL3::MDCommandBuffer *p_command_buffer, MTL::Texture *p_texture, const SurfaceMetadata &p_metadata) {
	if (state == nullptr || p_command_buffer == nullptr || p_texture == nullptr) {
		return;
	}

	CaptureFrameResult frame;
	if (!state->reserve_frame(frame)) {
		return;
	}

	frame.width = p_texture->width();
	frame.height = p_texture->height();
	frame.pixel_format_value = static_cast<uint64_t>(p_texture->pixelFormat());
	frame.hdr_enabled = p_metadata.hdr_enabled;
	frame.hdr_reference_luminance_nits = p_metadata.hdr_reference_luminance;
	frame.hdr_linear_luminance_scale = p_metadata.hdr_linear_luminance_scale;
	frame.hdr_max_luminance_nits = p_metadata.hdr_max_luminance;
	frame.hdr_max_linear_output_value = p_metadata.hdr_linear_luminance_scale > 0.0f ? p_metadata.hdr_max_luminance / p_metadata.hdr_linear_luminance_scale : 0.0;

	uint64_t bytes_per_pixel = 0;
	switch (p_texture->pixelFormat()) {
		case MTL::PixelFormatBGRA8Unorm:
			bytes_per_pixel = 4;
			frame.pixel_format = "MTLPixelFormatBGRA8Unorm";
			frame.rd_format = "DATA_FORMAT_B8G8R8A8_UNORM";
			frame.component_type = "UNORM";
			frame.component_bits = 8;
			frame.channel_order = "BGRA";
			frame.color_space = "COLOR_SPACE_REC709_NONLINEAR_SRGB";
			break;
		case MTL::PixelFormatRGBA16Float:
			bytes_per_pixel = 8;
			frame.pixel_format = "MTLPixelFormatRGBA16Float";
			frame.rd_format = "DATA_FORMAT_R16G16B16A16_SFLOAT";
			frame.component_type = "FLOAT";
			frame.component_bits = 16;
			frame.channel_order = "RGBA";
			frame.color_space = "COLOR_SPACE_REC709_LINEAR";
			break;
		default:
			state->fail_reserved_frame(std::move(frame), vformat("unsupported MTLPixelFormat value %d", static_cast<uint64_t>(p_texture->pixelFormat())));
			return;
	}

	if (frame.width == 0 || frame.height == 0 || frame.width > UINT64_MAX / bytes_per_pixel) {
		state->fail_reserved_frame(std::move(frame), "invalid or overflowing drawable dimensions");
		return;
	}
	frame.tight_bytes_per_row = frame.width * bytes_per_pixel;
	frame.bytes_per_row = frame.tight_bytes_per_row;
	frame.staging_bytes_per_row = (frame.tight_bytes_per_row + STAGING_ROW_ALIGNMENT - 1) & ~(STAGING_ROW_ALIGNMENT - 1);
	if (frame.height > UINT64_MAX / frame.staging_bytes_per_row) {
		state->fail_reserved_frame(std::move(frame), "overflowing drawable staging buffer size");
		return;
	}
	const uint64_t staging_size = frame.staging_bytes_per_row * frame.height;

	NS::SharedPtr<MTL::Buffer> staging_buffer = NS::TransferPtr(state->device->newBuffer(staging_size, MTL::ResourceStorageModeShared));
	if (staging_buffer.get() == nullptr) {
		state->fail_reserved_frame(std::move(frame), "Metal could not allocate the shared staging buffer");
		return;
	}

	if (!p_command_buffer->encode_pre_present_copy(p_texture, staging_buffer.get(), frame.staging_bytes_per_row, frame.height)) {
		state->fail_reserved_frame(std::move(frame), "Metal could not encode the drawable-to-buffer blit");
		return;
	}

	std::shared_ptr<State> callback_state = state;
	{
		std::lock_guard<std::mutex> lock(callback_state->mutex);
		callback_state->pending_count++;
	}

	MTL::CommandBuffer *metal_command_buffer = p_command_buffer->get_command_buffer();
	metal_command_buffer->addCompletedHandler([callback_state, staging_buffer, frame](MTL::CommandBuffer *p_completed_command_buffer) mutable {
		{
			std::lock_guard<std::mutex> lock(callback_state->mutex);
			if (!callback_state->accept_completions) {
				if (callback_state->pending_count > 0) {
					callback_state->pending_count--;
				}
				callback_state->condition.notify_all();
				return;
			}
		}

		const MTL::CommandBufferStatus metal_status = p_completed_command_buffer->status();
		frame.command_buffer_status = command_buffer_status_name(metal_status);
		if (metal_status != MTL::CommandBufferStatusCompleted) {
			frame.status = "failed";
			frame.failure = "Metal command buffer did not complete successfully";
			if (NS::Error *error = p_completed_command_buffer->error()) {
				frame.failure += ": " + String(error->localizedDescription()->utf8String());
			}
			callback_state->finish_frame(std::move(frame));
			return;
		}

		const uint8_t *staging_bytes = static_cast<const uint8_t *>(staging_buffer->contents());
		if (staging_bytes == nullptr) {
			frame.status = "failed";
			frame.failure = "Metal staging buffer has no CPU-visible contents";
			callback_state->finish_frame(std::move(frame));
			return;
		}

		Vector<uint8_t> tight_bytes;
		tight_bytes.resize(frame.tight_bytes_per_row * frame.height);
		uint8_t *tight_write = tight_bytes.ptrw();
		for (uint64_t row = 0; row < frame.height; row++) {
			std::memcpy(tight_write + row * frame.tight_bytes_per_row, staging_bytes + row * frame.staging_bytes_per_row, frame.tight_bytes_per_row);
		}

		unsigned char sha256[32];
		if (CryptoCore::sha256(tight_bytes.ptr(), tight_bytes.size(), sha256) != OK) {
			frame.status = "failed";
			frame.failure = "could not compute SHA-256 for captured bytes";
			callback_state->finish_frame(std::move(frame));
			return;
		}
		frame.raw_sha256 = String::hex_encode_buffer(sha256, 32);

		const Error raw_error = write_buffer_atomic(callback_state->output_directory.path_join(frame.raw_path), tight_bytes.ptr(), tight_bytes.size());
		if (raw_error != OK) {
			frame.status = "failed";
			frame.failure = vformat("could not write tightly packed raw capture (error %d)", raw_error);
			callback_state->finish_frame(std::move(frame));
			return;
		}

		frame.completed = true;
		frame.status = "completed";
		Dictionary sidecar;
		sidecar["schema_version"] = static_cast<int64_t>(CAPTURE_SCHEMA_VERSION);
		sidecar["source"] = "cametal_drawable_pre_present";
		sidecar["capture_source"] = "cametal_drawable_pre_present";
		sidecar["api"] = "CAMetalDrawable";
		sidecar["frame"] = frame.to_dictionary();
		const Error sidecar_error = write_text_atomic(callback_state->output_directory.path_join(frame.metadata_path), JSON::stringify(sidecar, "\t", true, true) + "\n");
		if (sidecar_error != OK) {
			frame.completed = false;
			frame.status = "failed";
			frame.failure = vformat("could not write capture metadata sidecar (error %d)", sidecar_error);
		}
		callback_state->finish_frame(std::move(frame));
	});
}

void MetalPrePresentCapture::shutdown() {
	if (state == nullptr) {
		return;
	}

	std::unique_lock<std::mutex> lock(state->mutex);
	if (state->shutdown_called) {
		return;
	}
	state->shutdown_called = true;
	const bool completed = state->condition.wait_for(lock, std::chrono::milliseconds(SHUTDOWN_WAIT_MSEC), [capture_state = state]() {
		return capture_state->pending_count == 0;
	});
	if (!completed) {
		state->shutdown_timed_out = true;
		state->accept_completions = false;
		for (std::pair<const uint64_t, CaptureFrameResult> &entry : state->frames) {
			if (entry.second.status == "scheduled") {
				entry.second.status = "failed";
				entry.second.failure = "capture did not complete before shutdown timeout";
			}
		}
	}
	const Error manifest_error = state->write_manifest_locked();
	if (manifest_error != OK) {
		ERR_PRINT(vformat("Metal pre-present capture could not write final manifest '%s' (error %d).", state->manifest_path, manifest_error));
	}
}

MetalPrePresentCapture::~MetalPrePresentCapture() {
	shutdown();
}

#endif // DEV_ENABLED && MACOS_ENABLED && METAL_ENABLED
