# Plan-only tests with a mock AWS provider. No AWS calls are made.
# Run from the module folder: terraform init -backend=false, then terraform test.

mock_provider "aws" {
  mock_data "aws_region" {
    defaults = {
      name = "us-east-1"
    }
  }

  mock_data "aws_subnet" {
    defaults = {
      vpc_id = "vpc-0123456789abcdef0"
    }
  }
}

variables {
  scheduler_role_arn = "arn:aws:iam::123456789012:role/portfolio-dev-scheduler"
}

# Spot was dropped on 2026-11-13 (platform ADR-0033): AWS reclaimed the box or had no capacity on most
# nights from 2026-11-10, and a short nightly run costs little more on demand.
run "runs_on_demand_so_aws_cannot_take_it_back" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
  }

  assert {
    condition     = length(aws_instance.box_on_demand[0].instance_market_options) == 0
    error_message = "The session box must run on demand, not on spot capacity."
  }
}

# On 2026-11-13 removing the spot block left both existing spot boxes in place (the plans said
# "No changes"), so the box must refuse to be spot rather than only leave the block out.
run "refuses_to_be_a_spot_box" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
  }

  override_resource {
    target          = aws_instance.box_on_demand[0]
    override_during = plan
    values = {
      instance_lifecycle = "spot"
    }
  }

  expect_failures = [aws_instance.box_on_demand]
}

run "starts_each_night_at_1000_utc" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
    scheduler_role_arn    = "arn:aws:iam::123456789012:role/portfolio-dev-scheduler"
  }

  assert {
    condition     = aws_scheduler_schedule.start[0].schedule_expression == "cron(0 10 * * ? *)"
    error_message = "The box must start at 10:00 UTC every night."
  }

  assert {
    condition     = aws_scheduler_schedule.start[0].schedule_expression_timezone == "UTC"
    error_message = "The schedule must use UTC."
  }

  assert {
    condition     = strcontains(aws_scheduler_schedule.start[0].target[0].arn, "ec2:startInstances")
    error_message = "The start schedule must call EC2 startInstances."
  }
}

run "the_box_can_read_its_work_session_tag" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
  }

  assert {
    condition     = aws_instance.box_on_demand[0].metadata_options[0].instance_metadata_tags == "enabled"
    error_message = "The watchdog reads the WorkSessionUntil tag from the instance metadata, so tags must be readable there."
  }

  assert {
    condition     = aws_instance.box_on_demand[0].metadata_options[0].http_tokens == "required"
    error_message = "The box must keep requiring version 2 of the metadata service."
  }
  # The pipelines run in k3s pods, one network hop further from the metadata service, and
  # reach AWS with the box's role through it. Amazon Linux 2023 sets 2, but another image
  # might set 1, so the module sets it.
  assert {
    condition     = aws_instance.box_on_demand[0].metadata_options[0].http_put_response_hop_limit == 2
    error_message = "Pods on the box need a metadata hop limit of 2 to reach the box's role."
  }
}

run "start_gives_up_after_two_hours_without_capacity" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
  }

  assert {
    condition     = length(aws_scheduler_schedule.start[0].target[0].retry_policy) == 1
    error_message = "The start schedule must set its own retry policy, because the default retries for 24 hours."
  }

  assert {
    condition     = aws_scheduler_schedule.start[0].target[0].retry_policy[0].maximum_event_age_in_seconds == 7200
    error_message = "The start must stop retrying after 2 hours, so a 2-hour run still ends before the 14:00 UTC hard stop."
  }
}

run "hard_stop_ends_the_session_four_hours_after_start" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
    scheduler_role_arn    = "arn:aws:iam::123456789012:role/portfolio-dev-scheduler"
  }

  assert {
    condition     = aws_scheduler_schedule.hard_stop[0].schedule_expression == "cron(0 14 * * ? *)"
    error_message = "The hard stop must be 14:00 UTC, four hours after the 10:00 start."
  }

  assert {
    condition     = strcontains(aws_scheduler_schedule.hard_stop[0].target[0].arn, "ec2:stopInstances")
    error_message = "The hard stop schedule must call EC2 stopInstances."
  }
}

run "burstable_box_uses_standard_credit_mode" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
    instance_type         = "t4g.2xlarge"
  }

  assert {
    condition     = aws_instance.box_on_demand[0].credit_specification[0].cpu_credits == "standard"
    error_message = "A t4g box must use standard credit mode, so it never bills for surplus credits."
  }
}

run "heavy_batch_box_has_no_credit_setting" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
    instance_type         = "m7g.2xlarge"
  }

  assert {
    condition     = length(aws_instance.box_on_demand[0].credit_specification) == 0
    error_message = "An m7g box is not burstable, so it must not set a credit mode."
  }
}

run "idle_alarm_stops_the_box" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
  }

  assert {
    condition     = contains(aws_cloudwatch_metric_alarm.idle[0].alarm_actions, "arn:aws:automate:us-east-1:ec2:stop")
    error_message = "The idle alarm must stop the box."
  }

  assert {
    condition     = aws_cloudwatch_metric_alarm.idle[0].metric_name == "CPUUtilization"
    error_message = "The idle alarm must watch CPU use."
  }

  # An alarm acts only when it moves into ALARM. If missing data counted as idle, a stopped
  # box would leave the alarm in ALARM, and a box started and left idle would never be stopped.
  assert {
    condition     = aws_cloudwatch_metric_alarm.idle[0].treat_missing_data == "missing"
    error_message = "A stopped box must leave the idle alarm waiting for data, not already in ALARM."
  }
}

run "tags_come_from_the_environment_except_the_name" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
  }

  assert {
    condition     = keys(aws_instance.box_on_demand[0].tags) == tolist(["Name"])
    error_message = "The provider's default tags set Project, Environment and ManagedBy, so the box must not set its own."
  }
}

run "rejects_an_instance_size_outside_the_plan" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
    instance_type         = "c7g.16xlarge"
  }

  expect_failures = [
    var.instance_type,
  ]
}

run "rejects_an_unknown_environment" {
  command = plan

  variables {
    env                   = "staging"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
  }

  expect_failures = [
    var.env,
  ]
}

run "schedules_are_enabled_by_default" {
  command = plan

  variables {
    env                   = "live"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-live-session-box"
  }

  assert {
    condition     = aws_scheduler_schedule.start[0].state == "ENABLED" && aws_scheduler_schedule.hard_stop[0].state == "ENABLED"
    error_message = "The start and the hard stop must be enabled by default."
  }
}

run "dev_can_turn_the_nightly_schedule_off" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
    schedule_enabled      = false
  }

  assert {
    condition     = aws_scheduler_schedule.start[0].state == "DISABLED"
    error_message = "With the schedule off, the box must not start by itself."
  }

  assert {
    condition     = aws_scheduler_schedule.hard_stop[0].state == "ENABLED"
    error_message = "The hard stop must stay on even when the nightly start is off, so a box I start by hand still stops."
  }
}

# Without its own group, AWS gives the box the VPC's default security group, which lets in
# traffic from anything else in that group. The first live apply showed it, and Terraform then
# kept trying to remove it.
run "the_box_has_its_own_security_group_with_no_inbound_rules" {
  command = plan

  variables {
    env                   = "live"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-live-session-box"
  }

  assert {
    condition     = aws_security_group.box[0].name == "portfolio-live-session-box" && aws_security_group.box[0].vpc_id == "vpc-0123456789abcdef0"
    error_message = "The box must get its own security group in its subnet's network."
  }

  assert {
    condition     = length(aws_security_group.box[0].ingress) == 0
    error_message = "The box must accept no inbound traffic; I reach it through Session Manager."
  }

  assert {
    condition     = length(aws_security_group.box[0].egress) == 1 && one(aws_security_group.box[0].egress).protocol == "-1"
    error_message = "The box must be able to reach out, to pull images and call AWS."
  }
}
# Dev needs no box: nothing is installed there, and a stopped box still pays for its disk.
run "a_switched_off_box_creates_nothing" {
  command = plan

  variables {
    env                   = "dev"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-dev-session-box"
    enabled               = false
  }

  assert {
    condition = (
      length(aws_instance.box_on_demand) == 0 &&
      length(aws_security_group.box) == 0 &&
      length(aws_scheduler_schedule.start) == 0 &&
      length(aws_scheduler_schedule.hard_stop) == 0 &&
      length(aws_cloudwatch_metric_alarm.idle) == 0
    )
    error_message = "A switched-off box must create no instance, security group, schedule or alarm."
  }

  assert {
    condition     = output.instance_id == null && output.idle_alarm_name == null
    error_message = "A switched-off box has no instance ID and no alarm name."
  }
}

run "the_box_is_on_unless_switched_off" {
  command = plan

  variables {
    env                   = "live"
    ami_id                = "ami-0123456789abcdef0"
    subnet_id             = "subnet-0123456789abcdef0"
    instance_profile_name = "portfolio-live-session-box"
  }

  assert {
    condition = (
      length(aws_instance.box_on_demand) == 1 &&
      length(aws_security_group.box) == 1 &&
      length(aws_scheduler_schedule.start) == 1 &&
      length(aws_scheduler_schedule.hard_stop) == 1 &&
      length(aws_cloudwatch_metric_alarm.idle) == 1
    )
    error_message = "Without the switch, the module must create the box and its guards as before."
  }
}
