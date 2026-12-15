output "instance_id" {
  description = "ID of the session box, or null when the environment has none. Use it to start the box by hand or to read its state."
  value       = one(aws_instance.box_on_demand[*].id)
}

output "idle_alarm_name" {
  description = "Name of the alarm that stops the box when it is idle, or null when the environment has no box."
  value       = one(aws_cloudwatch_metric_alarm.idle[*].alarm_name)
}
