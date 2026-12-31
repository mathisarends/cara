from datetime import datetime

from .alarms import Alarm
from .models import Automation, TaskResult

_WORKING_ALONE = (
    "Nobody is listening during this run. If the result depends on a decision "
    "only the user can make, ask the user; decide everything else yourself and "
    "name the assumptions you made. Work thoroughly with your tools. Your final "
    "answer is passed on to the user by voice: give the result and what it "
    "rests on in plain sentences."
)


def reminder_prompt(reminder: Automation, late_since: datetime | None) -> str:
    set_at = reminder.created_at.strftime("%H:%M on %A")
    lines = [
        f"[Automation] A reminder the user set at {set_at} is due now.",
        f"Reminder: {reminder.instruction}",
        "Remind the user now in one or two short spoken sentences.",
    ]
    if late_since is not None:
        due_at = late_since.strftime("%H:%M on %A")
        lines.append(f"It was due at {due_at}; say briefly that it comes late.")
    return "\n".join(lines)


def trigger_prompt(trigger: Automation, room_id: str, spoken_in: str | None) -> str:
    set_at = trigger.created_at.strftime("%H:%M on %A")
    lines = [
        f"[Automation] Someone just entered room {room_id}. At {set_at} the user "
        "asked you to act on that.",
        f"Request: {trigger.instruction}",
        "Do it now. If it is something to remember, remind them in one or two "
        "short spoken sentences.",
        "The sensors cannot tell who came in, so anyone may be listening. Say "
        "nothing private beyond what the request itself asks for.",
    ]
    if spoken_in != room_id:
        lines.append(
            f"Room {room_id} has no speaker, so you are heard elsewhere: say "
            "which room this is about."
        )
    return "\n".join(lines)


def alarm_prompt(alarm: Alarm, due_at: datetime, late_since: datetime | None) -> str:
    label = f" '{alarm.label}'" if alarm.label else ""
    ringing = (
        f"[Automation] The user's alarm{label} for {due_at:%H:%M} is ringing now "
        f"(alarm ID {alarm.automation_id})."
    )
    lines = [ringing]
    if late_since is not None:
        lines.append("It rings late because Cara was not running; say so briefly.")
    if alarm.wake_up is None:
        lines.append(
            "Wake the user now in one or two short, friendly spoken sentences "
            "and tell them the time."
        )
    else:
        lines.append(f"How the user wants to be woken: {alarm.wake_up}")
        lines.append(
            "Start waking them that way now and keep what you say short and "
            "gentle. Leave anything that runs on, such as lights that brighten "
            "over several minutes, running in the background. When the user "
            "says it is enough or that they do not need it, stop what you "
            "started."
        )
    return "\n".join(lines)


def routine_prompt(routine: Automation) -> str:
    destination = (
        f" The scheduled room is {routine.room_id}." if routine.room_id else ""
    )
    return (
        f"[Automation] Carry out this routine now: {routine.instruction}\n"
        f"It runs on the cron schedule {routine.cron} "
        f"({routine.timezone}).{destination} "
        "Nobody is listening during this run and you cannot ask questions. "
        "Your final answer is passed on to the user by voice, so write only "
        "what they should hear, in a few short sentences."
    )


def routine_report(routine: Automation, result: str) -> str:
    return (
        f"[Automation] The routine '{routine.instruction}' just ran in the "
        f"background. Its result:\n{result}\n"
        "Tell the user in short spoken sentences."
    )


def routine_failure(routine: Automation) -> str:
    return (
        f"[Automation] The routine '{routine.instruction}' failed with an "
        "error and did not run this time. Tell the user in one short spoken "
        "sentence."
    )


def task_prompt(task: Automation) -> str:
    destination = f" It was handed off in room {task.room_id}." if task.room_id else ""
    return (
        f"[Automation] Work on this task now: {task.instruction}\n"
        f"The user handed it off during a conversation and is not "
        f"waiting.{destination} "
        f"{_WORKING_ALONE}"
    )


def follow_up_prompt(task: Automation) -> str:
    return (
        f"[Automation] The user followed up on this task: {task.follow_up}\n"
        "Build on what you found before and look into only what the follow-up "
        f"needs. The user is not waiting. {_WORKING_ALONE}"
    )


def task_message(message: str) -> str:
    return (
        f"<user_message>The user said about this task: {message}</user_message>\n"
        "Apply it to your work if it changes it, and reuse what you have found."
    )


def question_prompt(task: Automation, question: str) -> str:
    return (
        f"[Automation] {_task_subject(task)} (ID {task.automation_id}) asks the "
        f"user: {question}\n"
        "Ask the user this in one short spoken sentence and pass their answer "
        "on with message_background_task. When the question asks for yes or "
        'no, pass on just yes or no, as the user meant it: "mach ruhig" is '
        'yes, "lieber nicht" is no. If they do not answer, the task goes on '
        "with its own assumption."
    )


def task_report(task: Automation, result: TaskResult) -> str:
    follow_up = (
        f"They can ask you for the details, or follow up on the task with "
        f"message_background_task (ID {task.automation_id})."
    )
    if result.finished:
        return (
            f"[Automation] {_task_subject(task)} is done. "
            f"Its result:\n{result.text}\n"
            f"Tell the user what came out of it in short spoken sentences. {follow_up}"
        )
    return (
        f"[Automation] {_task_subject(task)} reached its limit before it was "
        f"finished. What it found until then:\n{result.text}\n"
        "Tell the user in short spoken sentences, and say that the result is "
        f"incomplete. {follow_up}"
    )


def task_failure(task: Automation, cause: str) -> str:
    return (
        f"[Automation] {_task_subject(task)} {cause} and has no result. Tell "
        "the user in one short spoken sentence."
    )


def _task_subject(task: Automation) -> str:
    subject = f"The background task '{task.instruction}'"
    if task.follow_up is None:
        return subject
    return f"The follow-up '{task.follow_up}' on {subject[0].lower()}{subject[1:]}"
