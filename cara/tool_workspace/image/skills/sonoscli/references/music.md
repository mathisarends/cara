# Favorites, queues and linked services

For a saved Sonos favorite, use `sonos favorites list --name "Kitchen"`. Play the exact returned title with `sonos favorites open "TITLE" --name "Kitchen"`.

For a queued item, use `sonos queue list --name "Kitchen"`, then `sonos queue play 3 --name "Kitchen"` for the third entry. Positions start at one. Use `sonos queue clear --name "Kitchen"` when asked to empty the queue.

For music from a service linked to Sonos, search with `sonos smapi search "QUERY" --service "Spotify" --category tracks --name "Kitchen"`. Match the title and artist. Repeat the search with `--index N` and either `--open` to play the match or `--enqueue` to append it. Result indices start at one.
