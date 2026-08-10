extends Node

const WIDTH := 320
const HEIGHT := 240
const RESIZE_WIDTH := 257
const RESIZE_HEIGHT := 193
const RESULT_PREFIX := "GPU_FIXTURE_RESULT="
const DEFAULT_OUTPUT_DIR := "user://gpu_validation"
const COMPUTE_LOCAL_SIZE := 8
const CAPTURE_SCHEMA_VERSION := 1
const RESIZE_SETTLE_FRAMES := 2
const RESIZE_WAIT_FRAME_LIMIT := 120
const WINDOW_CAPTURE_ENV := "GODOT_MTL_PRE_PRESENT_CAPTURE"
const WINDOW_CAPTURE_ARM_FILE_ENV := "GODOT_MTL_PRE_PRESENT_CAPTURE_ARM_FILE"
const WINDOW_CAPTURE_COUNT_ENV := "GODOT_MTL_PRE_PRESENT_CAPTURE_COUNT"
const WINDOW_CAPTURE_MAX_FRAMES := 256
const FINAL_OUTPUT_CAPTURE_SOURCE := "logical_texture_final_blit"
const FIRST_FRAME_MARKER_SCHEMA := "godot_gpu_fixture_first_frame_v1"
const COMPUTE_SOURCE := """
#version 450

layout(local_size_x = 8, local_size_y = 1, local_size_z = 1) in;

layout(set = 0, binding = 0, std430) restrict readonly buffer InputBuffer {
	int values[];
} input_buffer;

layout(set = 0, binding = 1, std430) restrict writeonly buffer OutputBuffer {
	int values[];
} output_buffer;

void main() {
	uint index = gl_GlobalInvocationID.x;
	if (index >= 16) {
		return;
	}
	int value = input_buffer.values[index];
	output_buffer.values[index] = value * 3 + int(index * index) - 7;
}
"""

var _output_dir := ""
var _requested_mode := "unspecified"
var _validate_resize := false
var _size_changed_count := 0
var _particles: GPUParticles2D
var _first_frame_marker := ""


func _ready() -> void:
	_parse_user_arguments()
	get_viewport().size_changed.connect(_on_viewport_size_changed)
	_build_scene()
	call_deferred("_run_validation")


func _parse_user_arguments() -> void:
	var arguments := OS.get_cmdline_user_args()
	var index := 0
	while index < arguments.size():
		match arguments[index]:
			"--fixture-output-dir":
				if index + 1 < arguments.size():
					_output_dir = arguments[index + 1]
					index += 1
			"--fixture-mode":
				if index + 1 < arguments.size():
					_requested_mode = arguments[index + 1]
					index += 1
			"--fixture-validate-resize":
				_validate_resize = true
			"--fixture-first-frame-marker":
				if index + 1 < arguments.size():
					_first_frame_marker = arguments[index + 1]
					index += 1
		index += 1
	if _output_dir.is_empty():
		_output_dir = ProjectSettings.globalize_path(DEFAULT_OUTPUT_DIR)
	else:
		_output_dir = ProjectSettings.globalize_path(_output_dir)


func _on_viewport_size_changed() -> void:
	_size_changed_count += 1


func _build_scene() -> void:
	var world := Node3D.new()
	world.name = "Deterministic3D"
	add_child(world)

	var environment_resource := Environment.new()
	environment_resource.background_mode = Environment.BG_COLOR
	environment_resource.background_color = Color(0.012, 0.022, 0.055, 1.0)
	environment_resource.background_energy_multiplier = 1.0
	environment_resource.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	environment_resource.ambient_light_color = Color(0.18, 0.23, 0.35, 1.0)
	environment_resource.ambient_light_energy = 0.85
	environment_resource.tonemap_mode = Environment.TONE_MAPPER_FILMIC
	environment_resource.tonemap_exposure = 1.0
	environment_resource.tonemap_white = 2.0
	var world_environment := WorldEnvironment.new()
	world_environment.environment = environment_resource
	world.add_child(world_environment)

	var camera := Camera3D.new()
	camera.position = Vector3(0.0, 2.15, 6.6)
	camera.fov = 46.0
	camera.look_at_from_position(camera.position, Vector3(0.0, 0.15, 0.0), Vector3.UP)
	world.add_child(camera)

	var key_light := DirectionalLight3D.new()
	key_light.rotation_degrees = Vector3(-48.0, -32.0, 0.0)
	key_light.light_color = Color(1.0, 0.86, 0.72, 1.0)
	key_light.light_energy = 2.1
	key_light.shadow_enabled = false
	world.add_child(key_light)

	var fill_light := OmniLight3D.new()
	fill_light.position = Vector3(2.2, 1.8, 2.0)
	fill_light.omni_range = 7.0
	fill_light.light_color = Color(0.25, 0.48, 1.0, 1.0)
	fill_light.light_energy = 3.0
	fill_light.shadow_enabled = false
	world.add_child(fill_light)

	var ground := MeshInstance3D.new()
	var ground_mesh := PlaneMesh.new()
	ground_mesh.size = Vector2(8.0, 6.0)
	ground.mesh = ground_mesh
	ground.position = Vector3(0.0, -1.0, -0.45)
	var ground_material := StandardMaterial3D.new()
	ground_material.albedo_color = Color(0.045, 0.065, 0.095, 1.0)
	ground_material.metallic = 0.15
	ground_material.roughness = 0.62
	ground.material_override = ground_material
	world.add_child(ground)

	var shader_box := MeshInstance3D.new()
	var box_mesh := BoxMesh.new()
	box_mesh.size = Vector3(2.25, 1.45, 1.2)
	shader_box.mesh = box_mesh
	shader_box.position = Vector3(-1.05, -0.2, 0.0)
	shader_box.rotation_degrees = Vector3(-7.0, 22.0, 2.0)
	var spatial_shader := Shader.new()
	spatial_shader.code = """
shader_type spatial;
render_mode diffuse_burley, specular_schlick_ggx;

void fragment() {
	float stripe = step(0.48, fract(UV.x * 7.0 + UV.y * 3.0));
	vec3 low = vec3(0.58, 0.025, 0.018);
	vec3 high = vec3(1.0, 0.19, 0.055);
	ALBEDO = mix(low, high, stripe * 0.42);
	METALLIC = 0.18;
	ROUGHNESS = 0.31;
	EMISSION = vec3(0.055, 0.004, 0.001) * (1.0 - stripe);
}
"""
	var shader_material := ShaderMaterial.new()
	shader_material.shader = spatial_shader
	shader_box.material_override = shader_material
	world.add_child(shader_box)

	var sphere := MeshInstance3D.new()
	var sphere_mesh := SphereMesh.new()
	sphere_mesh.radius = 0.82
	sphere_mesh.height = 1.64
	sphere.mesh = sphere_mesh
	sphere.position = Vector3(1.25, -0.15, -0.25)
	var sphere_material := StandardMaterial3D.new()
	sphere_material.albedo_color = Color(0.035, 0.34, 0.78, 1.0)
	sphere_material.metallic = 0.65
	sphere_material.roughness = 0.22
	sphere.material_override = sphere_material
	world.add_child(sphere)

	_build_canvas_features()


func _build_canvas_features() -> void:
	var overlay_layer := CanvasLayer.new()
	overlay_layer.layer = 5
	add_child(overlay_layer)

	var shader_band := ColorRect.new()
	shader_band.position = Vector2(18.0, 187.0)
	shader_band.size = Vector2(284.0, 31.0)
	shader_band.mouse_filter = Control.MOUSE_FILTER_IGNORE
	var band_shader := Shader.new()
	band_shader.code = """
shader_type canvas_item;
render_mode unshaded;

void fragment() {
	float cells = step(0.5, fract(UV.x * 18.0));
	float edge = smoothstep(0.0, 0.2, UV.y) * smoothstep(0.0, 0.2, 1.0 - UV.y);
	vec3 a = vec3(0.015, 0.42, 0.58);
	vec3 b = vec3(0.62, 0.16, 0.72);
	COLOR = vec4(mix(a, b, cells) * edge, 0.88);
}
"""
	var band_material := ShaderMaterial.new()
	band_material.shader = band_shader
	shader_band.material = band_material
	overlay_layer.add_child(shader_band)

	_particles = GPUParticles2D.new()
	_particles.name = "DeterministicGPUParticles"
	_particles.position = Vector2(160.0, 52.0)
	_particles.amount = 8
	_particles.lifetime = 8.0
	_particles.one_shot = false
	_particles.emitting = false
	_particles.fixed_fps = 30
	_particles.fract_delta = false
	_particles.interpolate = false
	_particles.local_coords = true
	_particles.use_fixed_seed = true
	_particles.seed = 0x13579BDF
	_particles.speed_scale = 0.0
	_particles.visibility_rect = Rect2(0.0, 0.0, WIDTH, HEIGHT)
	var particle_image := Image.create(13, 13, false, Image.FORMAT_RGBA8)
	particle_image.fill(Color(0.0, 0.0, 0.0, 0.0))
	for y in range(13):
		for x in range(13):
			var offset := Vector2(float(x - 6), float(y - 6))
			if offset.length_squared() <= 34.0:
				particle_image.set_pixel(x, y, Color(0.95, 0.84, 0.14, 1.0))
	_particles.texture = ImageTexture.create_from_image(particle_image)
	var particle_material := ParticleProcessMaterial.new()
	particle_material.gravity = Vector3.ZERO
	particle_material.initial_velocity_min = 0.0
	particle_material.initial_velocity_max = 0.0
	particle_material.scale_min = 1.0
	particle_material.scale_max = 1.0
	particle_material.color = Color(1.0, 1.0, 1.0, 1.0)
	particle_material.particle_flag_disable_z = true
	_particles.process_material = particle_material
	overlay_layer.add_child(_particles)

	var post_layer := CanvasLayer.new()
	post_layer.layer = 100
	add_child(post_layer)
	var post_process := ColorRect.new()
	post_process.position = Vector2.ZERO
	post_process.size = Vector2(WIDTH, HEIGHT)
	post_process.mouse_filter = Control.MOUSE_FILTER_IGNORE
	var post_shader := Shader.new()
	post_shader.code = """
shader_type canvas_item;
render_mode unshaded;

uniform sampler2D screen_texture : hint_screen_texture, repeat_disable, filter_nearest;

void fragment() {
	vec4 source = textureLod(screen_texture, SCREEN_UV, 0.0);
	vec2 centered = SCREEN_UV * 2.0 - 1.0;
	float vignette = 1.0 - 0.105 * dot(centered, centered);
	vec3 graded = source.rgb * vignette;
	graded = graded * vec3(1.025, 0.995, 1.035) + vec3(0.003, 0.002, 0.006);
	COLOR = vec4(graded, 1.0);
}
"""
	var post_material := ShaderMaterial.new()
	post_material.shader = post_shader
	post_process.material = post_material
	post_layer.add_child(post_process)

	# These intentionally asymmetric markers are rendered after the fixture's
	# SCREEN_TEXTURE post-process. They make R/B channel swaps and vertical or
	# horizontal flips visible in both pre-blit and final-output captures.
	var calibration_layer := CanvasLayer.new()
	calibration_layer.layer = 200
	add_child(calibration_layer)
	var red_marker := ColorRect.new()
	red_marker.position = Vector2(5.0, 7.0)
	red_marker.size = Vector2(17.0, 11.0)
	red_marker.color = Color(1.0, 0.0, 0.0, 1.0)
	red_marker.mouse_filter = Control.MOUSE_FILTER_IGNORE
	calibration_layer.add_child(red_marker)
	var blue_marker := ColorRect.new()
	blue_marker.position = Vector2(WIDTH - 29.0, HEIGHT - 21.0)
	blue_marker.size = Vector2(23.0, 13.0)
	blue_marker.color = Color(0.0, 0.0, 1.0, 1.0)
	blue_marker.mouse_filter = Control.MOUSE_FILTER_IGNORE
	calibration_layer.add_child(blue_marker)


func _emit_deterministic_particles() -> void:
	var flags := (
		GPUParticles2D.EMIT_FLAG_POSITION
		| GPUParticles2D.EMIT_FLAG_ROTATION_SCALE
		| GPUParticles2D.EMIT_FLAG_VELOCITY
		| GPUParticles2D.EMIT_FLAG_COLOR
	)
	var positions := [
		Vector2(43.0, 43.0), Vector2(73.0, 61.0),
		Vector2(247.0, 48.0), Vector2(276.0, 74.0),
		Vector2(46.0, 149.0), Vector2(278.0, 145.0),
	]
	for index in positions.size():
		var transform := Transform2D(float(index) * 0.17, positions[index])
		_particles.emit_particle(transform, Vector2.ZERO, Color.WHITE, Color(0.0, 0.0, 0.0, 0.0), flags)
	_particles.request_particles_process(1.0 / 30.0, 0.0)


func _run_validation() -> void:
	var failures: Array[String] = []
	var readiness_failures: Array[String] = []
	var directory_error := DirAccess.make_dir_recursive_absolute(_output_dir)
	if directory_error != OK:
		failures.append("unable to create output directory: %s (%d)" % [_output_dir, directory_error])

	var renderer := _collect_renderer_information()
	if renderer.rendering_method != "forward_plus":
		failures.append("expected Forward+, got %s" % renderer.rendering_method)
	if renderer.rendering_driver != "metal":
		failures.append("expected Metal, got %s" % renderer.rendering_driver)
	if not renderer.rendering_device_present:
		failures.append("main RenderingDevice is unavailable")
	if renderer.rendering_device_present and renderer.logical_device_handle == 0:
		failures.append("main RenderingDevice returned a zero logical-device handle")
	if renderer.rendering_device_present and renderer.command_queue_handle == 0:
		failures.append("main RenderingDevice returned a zero command-queue handle")
	if _requested_mode == "offscreen" and renderer.display_server != "macos-offscreen":
		failures.append("offscreen fixture did not select macos-offscreen DisplayServer: %s" % renderer.display_server)
	if _requested_mode == "window" and renderer.display_server == "macos-offscreen":
		failures.append("window fixture unexpectedly selected macos-offscreen DisplayServer")

	var compute := _run_compute_validation()
	if not compute.passed:
		failures.append("compute validation failed: %s" % compute.failure)

	_emit_deterministic_particles()
	for frame_index in range(8):
		await RenderingServer.frame_post_draw
		if frame_index == 0:
			_write_first_frame_marker()

	var particle_rect := _particles.capture_rect()
	var particle_functional := particle_rect.size.x > 0.0 and particle_rect.size.y > 0.0
	if not particle_functional:
		failures.append("GPU particles did not report a non-empty capture rectangle")

	await RenderingServer.frame_post_draw
	var pre_final_blit := _save_root_viewport()
	if not pre_final_blit.passed:
		failures.append("pre-final-blit viewport validation failed: %s" % pre_final_blit.failure)

	var window_reference_capture: Dictionary = await _coordinate_window_reference_capture(renderer.display_server)
	if window_reference_capture.requested and not window_reference_capture.passed:
		failures.append("window drawable capture coordination failed: %s" % window_reference_capture.failure)

	var final_output: Dictionary = await _capture_final_output(renderer.display_server)
	if renderer.display_server == "macos-offscreen":
		if final_output.status == "not_ready":
			readiness_failures.append(final_output.failure)
		elif not final_output.passed:
			failures.append("final logical-screen validation failed: %s" % final_output.failure)
	elif final_output.status != "not_applicable":
		failures.append("normal-window fixture attempted a physical screen capture")

	var status := "pass"
	var exit_code := 0
	if not failures.is_empty():
		status = "fail"
		exit_code = 1
	elif not readiness_failures.is_empty():
		status = "final_output_not_ready"
		exit_code = 2

	var result := {
		"schema_version": 2,
		"event": "gpu_fixture_result",
		"passed": status == "pass",
		"status": status,
		"requested_mode": _requested_mode,
		"output_dir": _output_dir,
		"failures": failures,
		"readiness_failures": readiness_failures,
		"renderer": renderer,
		"compute": compute,
		"features": {
			"deterministic_3d_scene": true,
			"spatial_shader": true,
			"canvas_shader": true,
			"screen_texture_postprocess": true,
			"gpu_particles": {
				"functional": particle_functional,
				"fixed_seed": _particles.use_fixed_seed,
				"seed": _particles.seed,
				"fixed_fps": _particles.fixed_fps,
				"time_frozen": _particles.speed_scale == 0.0,
				"capture_rect": _rect_to_array(particle_rect),
			},
		},
		"pre_final_blit": pre_final_blit,
		"final_output": final_output,
		"window_reference_capture": window_reference_capture,
	}
	_write_result(result)
	get_tree().quit(exit_code)


func _write_first_frame_marker() -> void:
	if _first_frame_marker.is_empty():
		return
	var marker := FileAccess.open(_first_frame_marker, FileAccess.WRITE)
	if marker == null:
		return
	marker.store_line(JSON.stringify({
		"schema": FIRST_FRAME_MARKER_SCHEMA,
		"ticks_usec": Time.get_ticks_usec(),
		"frame": Engine.get_process_frames(),
	}))


func _collect_renderer_information() -> Dictionary:
	var rd := RenderingServer.get_rendering_device()
	var result := {
		"display_server": DisplayServer.get_name(),
		"rendering_method": RenderingServer.get_current_rendering_method(),
		"rendering_driver": RenderingServer.get_current_rendering_driver_name(),
		"adapter_vendor": RenderingServer.get_video_adapter_vendor(),
		"adapter_name": RenderingServer.get_video_adapter_name(),
		"adapter_api_version": RenderingServer.get_video_adapter_api_version(),
		"rendering_device_present": rd != null,
		"rd_vendor": "",
		"rd_device": "",
		"logical_device_handle": 0,
		"command_queue_handle": 0,
	}
	if rd != null:
		result.rd_vendor = rd.get_device_vendor_name()
		result.rd_device = rd.get_device_name()
		result.logical_device_handle = rd.get_driver_resource(RenderingDevice.DRIVER_RESOURCE_LOGICAL_DEVICE, RID(), 0)
		result.command_queue_handle = rd.get_driver_resource(RenderingDevice.DRIVER_RESOURCE_COMMAND_QUEUE, RID(), 0)
	return result


func _run_compute_validation() -> Dictionary:
	var compute_input := _make_compute_input()
	var result := {
		"passed": false,
		"failure": "",
		"uses_main_rendering_device": true,
		"element_count": compute_input.size(),
		"local_size": COMPUTE_LOCAL_SIZE,
		"dispatch_groups": 0,
		"barrier_inserted": false,
		"input": _packed_int32_to_array(compute_input),
		"expected": [],
		"actual": [],
	}
	var expected := PackedInt32Array()
	for index in compute_input.size():
		expected.append(compute_input[index] * 3 + index * index - 7)
	result.expected = _packed_int32_to_array(expected)

	var rd := RenderingServer.get_rendering_device()
	if rd == null:
		result.failure = "RenderingServer.get_rendering_device() returned null"
		return result

	var shader_source := RDShaderSource.new()
	shader_source.source_compute = COMPUTE_SOURCE
	var spirv := rd.shader_compile_spirv_from_source(shader_source, false)
	if spirv == null:
		result.failure = "compute shader compiler returned null"
		return result
	if not spirv.compile_error_compute.is_empty():
		result.failure = "shader compile error: %s" % spirv.compile_error_compute
		return result

	var shader := rd.shader_create_from_spirv(spirv, "macos_gpu_offscreen_fixture_compute")
	if not shader.is_valid():
		result.failure = "unable to create compute shader"
		return result
	var input_bytes := compute_input.to_byte_array()
	var output_bytes := PackedByteArray()
	output_bytes.resize(input_bytes.size())
	output_bytes.fill(0)
	var input_buffer := rd.storage_buffer_create(input_bytes.size(), input_bytes)
	var output_buffer := rd.storage_buffer_create(output_bytes.size(), output_bytes)
	if not input_buffer.is_valid() or not output_buffer.is_valid():
		result.failure = "unable to create storage buffers"
		_free_compute_resources(rd, RID(), RID(), input_buffer, output_buffer, shader)
		return result

	var input_uniform := RDUniform.new()
	input_uniform.uniform_type = RenderingDevice.UNIFORM_TYPE_STORAGE_BUFFER
	input_uniform.binding = 0
	input_uniform.add_id(input_buffer)
	var output_uniform := RDUniform.new()
	output_uniform.uniform_type = RenderingDevice.UNIFORM_TYPE_STORAGE_BUFFER
	output_uniform.binding = 1
	output_uniform.add_id(output_buffer)
	var uniforms: Array[RDUniform] = [input_uniform, output_uniform]
	var uniform_set := rd.uniform_set_create(uniforms, shader, 0)
	var pipeline := rd.compute_pipeline_create(shader)
	if not rd.uniform_set_is_valid(uniform_set) or not rd.compute_pipeline_is_valid(pipeline):
		result.failure = "unable to create compute uniform set or pipeline"
		_free_compute_resources(rd, uniform_set, pipeline, input_buffer, output_buffer, shader)
		return result

	var group_count := ceili(float(compute_input.size()) / float(COMPUTE_LOCAL_SIZE))
	var compute_list := rd.compute_list_begin()
	rd.compute_list_bind_compute_pipeline(compute_list, pipeline)
	rd.compute_list_bind_uniform_set(compute_list, uniform_set, 0)
	rd.compute_list_dispatch(compute_list, group_count, 1, 1)
	rd.compute_list_add_barrier(compute_list)
	rd.compute_list_end()
	result.dispatch_groups = group_count
	result.barrier_inserted = true

	var actual_bytes := rd.buffer_get_data(output_buffer)
	var actual := actual_bytes.to_int32_array()
	result.actual = _packed_int32_to_array(actual)
	if actual_bytes.size() != output_bytes.size():
		result.failure = "readback byte count mismatch: expected %d, got %d" % [output_bytes.size(), actual_bytes.size()]
	elif actual != expected:
		result.failure = "readback values differ from exact expected values"
	else:
		result.passed = true

	_free_compute_resources(rd, uniform_set, pipeline, input_buffer, output_buffer, shader)
	return result


func _free_compute_resources(rd: RenderingDevice, uniform_set: RID, pipeline: RID, input_buffer: RID, output_buffer: RID, shader: RID) -> void:
	for resource in [uniform_set, pipeline, input_buffer, output_buffer, shader]:
		if resource.is_valid():
			rd.free_rid(resource)


func _save_root_viewport() -> Dictionary:
	var image := get_viewport().get_texture().get_image()
	return _save_rgba8_capture(
		image,
		"viewport_pre_final_blit",
		"root_viewport_pre_final_blit",
		"pre_final_compositor_blit",
		Vector2i(WIDTH, HEIGHT),
		"render_target_color_space_not_exposed",
	)


func _coordinate_window_reference_capture(display_server_name: String) -> Dictionary:
	var result := {
		"requested": false,
		"passed": true,
		"failure": "",
		"capture_source": "cametal_drawable_pre_present",
		"capture_api": "CAMetalDrawable",
		"arm_file": "",
		"requested_count": 0,
		"marker_created": false,
		"post_draw_frames_waited": 0,
	}
	if display_server_name == "macos-offscreen" or OS.get_environment(WINDOW_CAPTURE_ENV) != "1":
		return result

	result.requested = true
	var arm_file := OS.get_environment(WINDOW_CAPTURE_ARM_FILE_ENV)
	var count_text := OS.get_environment(WINDOW_CAPTURE_COUNT_ENV)
	var requested_count := count_text.to_int()
	result.arm_file = arm_file
	result.requested_count = requested_count
	if arm_file.is_empty() or not arm_file.is_absolute_path():
		result.passed = false
		result.failure = "%s must name an absolute marker path" % WINDOW_CAPTURE_ARM_FILE_ENV
		return result
	if str(requested_count) != count_text or requested_count < 1 or requested_count > WINDOW_CAPTURE_MAX_FRAMES:
		result.passed = false
		result.failure = "%s must be an integer in [1, %d]" % [WINDOW_CAPTURE_COUNT_ENV, WINDOW_CAPTURE_MAX_FRAMES]
		return result

	var marker := FileAccess.open(arm_file, FileAccess.WRITE)
	if marker == null:
		result.passed = false
		result.failure = "unable to create capture arm marker: %d" % FileAccess.get_open_error()
		return result
	marker.store_string("gpu_fixture_final_output_stable\n")
	marker.close()
	result.marker_created = true

	# The capture hook includes the first present which observes the marker. An
	# extra completed draw keeps the process alive beyond the bounded range so
	# its final asynchronous copy can finish before fixture shutdown.
	for _frame in range(requested_count + 1):
		await RenderingServer.frame_post_draw
		result.post_draw_frames_waited += 1
	return result


func _capture_final_output(display_server_name: String) -> Dictionary:
	if display_server_name != "macos-offscreen":
		return {
			"schema_version": CAPTURE_SCHEMA_VERSION,
			"capture_schema": "godot_macos_gpu_final_output_v1",
			"capture_source": "not_applicable_normal_window",
			"capture_api": "DisplayServer.screen_get_image",
			"stage": "post_final_compositor_blit",
			"attempted": false,
			"passed": true,
			"status": "not_applicable",
			"failure": "normal macOS screen_get_image is a physical-screen screenshot and is intentionally not called",
			"color_space": _final_output_color_space_metadata(),
			"resize_validation": { "requested": _validate_resize, "status": "not_applicable" },
		}

	var primary_image := DisplayServer.screen_get_image()
	if primary_image == null or primary_image.is_empty():
		return {
			"schema_version": CAPTURE_SCHEMA_VERSION,
			"capture_schema": "godot_macos_gpu_final_output_v1",
			"capture_source": FINAL_OUTPUT_CAPTURE_SOURCE,
			"capture_api": "DisplayServer.screen_get_image",
			"stage": "post_final_compositor_blit",
			"attempted": true,
			"passed": false,
			"status": "not_ready",
			"failure": "macos-offscreen DisplayServer returned an empty final logical-screen image",
			"color_space": _final_output_color_space_metadata(),
			"resize_validation": { "requested": _validate_resize, "status": "not_run" },
		}

	var result := _save_rgba8_capture(
		primary_image,
		"final_screen",
		FINAL_OUTPUT_CAPTURE_SOURCE,
		"post_final_compositor_blit",
		Vector2i(WIDTH, HEIGHT),
		"rec709_nonlinear_srgb",
	)
	result.attempted = true
	result.capture_api = "DisplayServer.screen_get_image"
	result.color_space = _final_output_color_space_metadata()
	if not result.passed:
		result.status = "fail"
		result.resize_validation = { "requested": _validate_resize, "status": "not_run" }
		return result

	await _wait_completed_frames(2)
	var repeat_image := DisplayServer.screen_get_image()
	var repeat := _save_rgba8_capture(
		repeat_image,
		"final_screen_repeat",
		FINAL_OUTPUT_CAPTURE_SOURCE,
		"post_final_compositor_blit",
		Vector2i(WIDTH, HEIGHT),
		"rec709_nonlinear_srgb",
	)
	result.repeat_capture = repeat
	result.determinism = {
		"comparison": "exact_rgba8_sha256",
		"passed": repeat.passed and result.raw_sha256 == repeat.raw_sha256,
		"primary_sha256": result.raw_sha256,
		"repeat_sha256": repeat.raw_sha256,
	}
	if not repeat.passed:
		result.passed = false
		result.status = "fail"
		result.failure = "repeat final-output capture failed: %s" % repeat.failure
	elif result.raw_sha256 != repeat.raw_sha256:
		result.passed = false
		result.status = "fail"
		result.failure = "final logical-screen output changed across two settled frames"

	if _validate_resize and result.passed:
		var resize_validation: Dictionary = await _run_resize_validation(result.raw_sha256)
		result.resize_validation = resize_validation
		if not resize_validation.passed:
			result.passed = false
			result.status = "fail"
			result.failure = "final logical-screen resize validation failed: %s" % resize_validation.failure
	else:
		result.resize_validation = {
			"requested": _validate_resize,
			"status": "not_run" if not _validate_resize else "blocked_by_primary_capture",
			"passed": not _validate_resize,
		}

	if result.passed:
		result.status = "pass"
	return result


func _run_resize_validation(initial_sha256: String) -> Dictionary:
	var result := {
		"requested": true,
		"passed": false,
		"status": "fail",
		"failure": "",
		"generation": "not_exposed_by_DisplayServer.screen_get_image",
		"same_size": {},
		"resized": {},
		"restored": {},
	}

	var no_op_callback_count := _size_changed_count
	DisplayServer.window_set_size(Vector2i(WIDTH, HEIGHT))
	await _wait_completed_frames(RESIZE_SETTLE_FRAMES)
	var same_size_image := DisplayServer.screen_get_image()
	var same_size := _save_rgba8_capture(
		same_size_image,
		"final_screen_same_size",
		FINAL_OUTPUT_CAPTURE_SOURCE,
		"post_final_compositor_blit",
		Vector2i(WIDTH, HEIGHT),
		"rec709_nonlinear_srgb",
	)
	same_size.size_changed_callback_delta = _size_changed_count - no_op_callback_count
	same_size.matches_initial_sha256 = same_size.passed and same_size.raw_sha256 == initial_sha256
	result.same_size = same_size
	if not same_size.passed:
		result.failure = "same-size capture failed: %s" % same_size.failure
		return result
	if same_size.size_changed_callback_delta != 0:
		result.failure = "same-size window_set_size unexpectedly emitted a size_changed callback"
		return result
	if not same_size.matches_initial_sha256:
		result.failure = "same-size no-op changed final-output pixels"
		return result

	var resized_wait: Dictionary = await _set_size_and_wait(Vector2i(RESIZE_WIDTH, RESIZE_HEIGHT))
	if not resized_wait.passed:
		result.failure = "resize to %dx%d did not settle: %s" % [RESIZE_WIDTH, RESIZE_HEIGHT, resized_wait.failure]
		return result
	var resized_image := DisplayServer.screen_get_image()
	var resized := _save_rgba8_capture(
		resized_image,
		"final_screen_257x193",
		FINAL_OUTPUT_CAPTURE_SOURCE,
		"post_final_compositor_blit",
		Vector2i(RESIZE_WIDTH, RESIZE_HEIGHT),
		"rec709_nonlinear_srgb",
	)
	resized.wait = resized_wait
	result.resized = resized
	if not resized.passed:
		result.failure = "resized capture failed: %s" % resized.failure
		return result

	var restored_wait: Dictionary = await _set_size_and_wait(Vector2i(WIDTH, HEIGHT))
	if not restored_wait.passed:
		result.failure = "restore to %dx%d did not settle: %s" % [WIDTH, HEIGHT, restored_wait.failure]
		return result
	var restored_image := DisplayServer.screen_get_image()
	var restored := _save_rgba8_capture(
		restored_image,
		"final_screen_restored",
		FINAL_OUTPUT_CAPTURE_SOURCE,
		"post_final_compositor_blit",
		Vector2i(WIDTH, HEIGHT),
		"rec709_nonlinear_srgb",
	)
	restored.wait = restored_wait
	restored.matches_initial_sha256 = restored.passed and restored.raw_sha256 == initial_sha256
	result.restored = restored
	if not restored.passed:
		result.failure = "restored capture failed: %s" % restored.failure
	elif not restored.matches_initial_sha256:
		result.failure = "restored 320x240 final output differs from the initial capture"
	else:
		result.passed = true
		result.status = "pass"
	return result


func _set_size_and_wait(target_size: Vector2i) -> Dictionary:
	var callback_count_before := _size_changed_count
	DisplayServer.window_set_size(target_size)
	var completed_frames := 0
	while completed_frames < RESIZE_WAIT_FRAME_LIMIT:
		await RenderingServer.frame_post_draw
		completed_frames += 1
		var callback_observed := _size_changed_count > callback_count_before
		var applied_size := DisplayServer.window_get_size()
		if callback_observed and applied_size == target_size and completed_frames >= RESIZE_SETTLE_FRAMES:
			return {
				"passed": true,
				"failure": "",
				"target_size": [target_size.x, target_size.y],
				"applied_size": [applied_size.x, applied_size.y],
				"size_changed_callback_delta": _size_changed_count - callback_count_before,
				"completed_frames": completed_frames,
			}
	var final_size := DisplayServer.window_get_size()
	return {
		"passed": false,
		"failure": "callback or applied-size condition was not observed before frame limit",
		"target_size": [target_size.x, target_size.y],
		"applied_size": [final_size.x, final_size.y],
		"size_changed_callback_delta": _size_changed_count - callback_count_before,
		"completed_frames": completed_frames,
	}


func _wait_completed_frames(count: int) -> void:
	for _frame in range(count):
		await RenderingServer.frame_post_draw


func _save_rgba8_capture(image: Image, stem: String, capture_source: String, stage: String, expected_size: Vector2i, expected_color_space: String) -> Dictionary:
	var result := {
		"schema_version": CAPTURE_SCHEMA_VERSION,
		"capture_schema": "godot_macos_gpu_capture_v1",
		"capture_source": capture_source,
		"stage": stage,
		"passed": false,
		"status": "fail",
		"failure": "",
		"width": 0,
		"height": 0,
		"format": -1,
		"source_image_format": -1,
		"canonical_image_format": Image.FORMAT_RGBA8,
		"canonical_format": "RGBA8",
		"color_space": {
			"expected": expected_color_space,
			"reported": null,
			"reported_by_capture_api": false,
		},
		"png_path": _output_dir.path_join(stem + ".png"),
		"rgba8_path": _output_dir.path_join(stem + ".rgba8"),
		"raw_sha256": "",
		"raw_byte_count": 0,
		"sample_unique_colors": 0,
		"samples": {},
		"calibration_pixels": {},
		"calibration_passed": false,
		"parity_metadata": _final_output_parity_metadata() if capture_source == FINAL_OUTPUT_CAPTURE_SOURCE else {},
	}
	if image == null or image.is_empty():
		result.failure = "capture image is empty"
		return result
	result.width = image.get_width()
	result.height = image.get_height()
	result.format = image.get_format()
	result.source_image_format = image.get_format()
	if capture_source == FINAL_OUTPUT_CAPTURE_SOURCE:
		result.parity_metadata.width = image.get_width()
		result.parity_metadata.height = image.get_height()
	if image.get_size() != expected_size:
		result.failure = "expected %dx%d, got %dx%d" % [expected_size.x, expected_size.y, image.get_width(), image.get_height()]
		return result

	var rgba8: Image = image.duplicate()
	rgba8.convert(Image.FORMAT_RGBA8)
	var raw_bytes: PackedByteArray = rgba8.get_data()
	result.raw_byte_count = raw_bytes.size()
	result.raw_sha256 = _sha256(raw_bytes)
	var raw_file := FileAccess.open(result.rgba8_path, FileAccess.WRITE)
	if raw_file == null:
		result.failure = "unable to open raw image output: %d" % FileAccess.get_open_error()
		return result
	raw_file.store_buffer(raw_bytes)
	raw_file.close()
	var png_error: int = rgba8.save_png(result.png_path)
	if png_error != OK:
		result.failure = "unable to save PNG: %d" % png_error
		return result

	var sample_points := {
		"top_left": _scaled_capture_point(Vector2i(8, 8), expected_size),
		"center": _scaled_capture_point(Vector2i(160, 120), expected_size),
		"left_object": _scaled_capture_point(Vector2i(112, 116), expected_size),
		"right_object": _scaled_capture_point(Vector2i(211, 115), expected_size),
		"shader_band": _scaled_capture_point(Vector2i(160, 202), expected_size),
		"particle": _scaled_capture_point(Vector2i(160, 52), expected_size),
		"bottom_right": _scaled_capture_point(Vector2i(311, 231), expected_size),
	}
	for sample_name in sample_points:
		var point: Vector2i = sample_points[sample_name]
		result.samples[sample_name] = {
			"point": [point.x, point.y],
			"rgba8": _color_to_rgba8(rgba8.get_pixelv(point)),
		}

	var red_point := _scaled_capture_point(Vector2i(13, 12), expected_size)
	var blue_point := _scaled_capture_point(Vector2i(302, 225), expected_size)
	var red_rgba := _color_to_rgba8(rgba8.get_pixelv(red_point))
	var blue_rgba := _color_to_rgba8(rgba8.get_pixelv(blue_point))
	result.calibration_pixels = {
		"red_top_left": { "point": [red_point.x, red_point.y], "rgba8": red_rgba },
		"blue_bottom_right": { "point": [blue_point.x, blue_point.y], "rgba8": blue_rgba },
	}
	result.calibration_passed = _is_red_dominant(red_rgba) and _is_blue_dominant(blue_rgba)

	var unique_colors := {}
	var step_x := maxi(1, expected_size.x / 20)
	var step_y := maxi(1, expected_size.y / 15)
	for y in range(step_y / 2, expected_size.y, step_y):
		for x in range(step_x / 2, expected_size.x, step_x):
			unique_colors[str(_color_to_rgba8(rgba8.get_pixel(x, y)))] = true
	result.sample_unique_colors = unique_colors.size()
	if raw_bytes.size() != expected_size.x * expected_size.y * 4:
		result.failure = "unexpected RGBA8 byte count: %d" % raw_bytes.size()
	elif unique_colors.size() < 12:
		result.failure = "rendered image lacks expected color diversity: %d sampled colors" % unique_colors.size()
	elif not result.calibration_passed:
		result.failure = "asymmetric red/blue calibration pixels do not have the expected channel dominance"
	else:
		result.passed = true
		result.status = "pass"
	return result


func _scaled_capture_point(base_point: Vector2i, size: Vector2i) -> Vector2i:
	return Vector2i(
		clampi(roundi(float(base_point.x) * float(size.x) / float(WIDTH)), 0, size.x - 1),
		clampi(roundi(float(base_point.y) * float(size.y) / float(HEIGHT)), 0, size.y - 1),
	)


func _is_red_dominant(rgba: Array[int]) -> bool:
	return rgba[0] >= 192 and rgba[0] >= rgba[1] + 96 and rgba[0] >= rgba[2] + 96 and rgba[3] >= 240


func _is_blue_dominant(rgba: Array[int]) -> bool:
	return rgba[2] >= 192 and rgba[2] >= rgba[0] + 96 and rgba[2] >= rgba[1] + 96 and rgba[3] >= 240


func _final_output_color_space_metadata() -> Dictionary:
	return {
		"expected": "rec709_nonlinear_srgb",
		"reported": null,
		"reported_by_capture_api": false,
		"note": "DisplayServer.screen_get_image does not expose screen color-space metadata",
	}


func _final_output_parity_metadata() -> Dictionary:
	return {
		"pixel_format": "MTLPixelFormatBGRA8Unorm",
		"pixel_format_value": 80,
		"rd_format": "DATA_FORMAT_B8G8R8A8_UNORM",
		"component_type": "UNORM",
		"component_bits": 8,
		"source_channel_order": "BGRA",
		"canonical_channel_order": "RGBA",
		"orientation": "top_to_bottom",
		"color_space": "COLOR_SPACE_REC709_NONLINEAR_SRGB",
		"hdr_enabled": false,
		"hdr_reference_luminance_nits": 200.0,
		"hdr_linear_luminance_scale": 200.0,
		"hdr_max_luminance_nits": 200.0,
		"hdr_max_linear_output_value": 1.0,
		"pre_rotation_degrees": 0,
	}


func _sha256(bytes: PackedByteArray) -> String:
	var context := HashingContext.new()
	if context.start(HashingContext.HASH_SHA256) != OK:
		return ""
	if context.update(bytes) != OK:
		return ""
	return context.finish().hex_encode()


func _make_compute_input() -> PackedInt32Array:
	return PackedInt32Array([
		-13, -8, -3, -1, 0, 1, 2, 5,
		7, 11, 19, 23, 31, 47, 63, 101,
	])


func _packed_int32_to_array(values: PackedInt32Array) -> Array[int]:
	var result: Array[int] = []
	for value in values:
		result.append(value)
	return result


func _color_to_rgba8(color: Color) -> Array[int]:
	return [
		clampi(roundi(color.r * 255.0), 0, 255),
		clampi(roundi(color.g * 255.0), 0, 255),
		clampi(roundi(color.b * 255.0), 0, 255),
		clampi(roundi(color.a * 255.0), 0, 255),
	]


func _rect_to_array(rect: Rect2) -> Array[float]:
	return [rect.position.x, rect.position.y, rect.size.x, rect.size.y]


func _write_result(result: Dictionary) -> void:
	var encoded := JSON.stringify(result)
	print(RESULT_PREFIX + encoded)
	var result_path := _output_dir.path_join("fixture_result.json")
	var file := FileAccess.open(result_path, FileAccess.WRITE)
	if file != null:
		file.store_string(encoded + "\n")
		file.close()
