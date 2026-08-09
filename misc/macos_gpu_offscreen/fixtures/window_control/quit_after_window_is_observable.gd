extends Node

const RUN_TIME_MSEC := 1500

var start_msec := 0


func _ready() -> void:
	start_msec = Time.get_ticks_msec()


func _process(_delta: float) -> void:
	if Time.get_ticks_msec() - start_msec >= RUN_TIME_MSEC:
		get_tree().quit()
