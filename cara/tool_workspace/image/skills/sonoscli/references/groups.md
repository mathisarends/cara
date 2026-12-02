# Grouping rooms

Inspect `sonos group status --format json` to identify the coordinator playing the requested audio and the rooms already in its group.

To have the kitchen join what is playing in the office, use `sonos group join --name "Kitchen" --to "Office"` if Office is the coordinator. The speaker named by `--name` moves, and `--to` identifies the destination coordinator. Check group status after the change.

Use `sonos group unjoin --name "Kitchen"` to detach the kitchen. For a request to dissolve its entire group, `sonos group solo --name "Kitchen"` also separates the other visible members. To have every visible speaker join the office, use `sonos group party --to "Office"`.
