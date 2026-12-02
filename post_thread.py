#!/usr/bin/env python3
"""Post a thread (each post replying to the one before) to Bluesky, Mastodon and Threads.

    python3 post_thread.py thread.txt                       # print it, send nothing
    python3 post_thread.py thread.txt --confirm             # all three
    python3 post_thread.py thread.txt --platform bluesky --confirm

The file holds the posts in order, separated by a line of three equals signs. An
"image:" line attaches a local picture, path then alt text after a bar; up to four
per post:

    I keep seeing retro YouTubers laugh at early home computers...
    image: ~/Pictures/zx81-advert.png | Sinclair ZX81 advert: kit £49.95, built £69.95
    ===
    For a start, a lot of them came as kits...

Threads wants pictures as public URLs, not uploads. So Bluesky goes first, and Threads
is given the same pictures from Bluesky's CDN, ending in @jpeg so it serves JPEG
rather than WebP (see post_images.py). Threads with pictures therefore needs Bluesky
in the same run. Replying on Threads needs the threads_manage_replies permission:
if the token predates it, run threads_token.py login again.

If a network fails partway, the posts already sent stay up, and the rest of that
network's thread is skipped rather than posted unthreaded.
"""
import argparse
import mimetypes
import time
from pathlib import Path

LIMITS = {'bluesky': 300, 'mastodon': 500, 'threads': 500}


def read_thread(path):
    posts = []
    for block in Path(path).expanduser().read_text().split('\n===\n'):
        lines, images = [], []
        for line in block.strip().splitlines():
            if line.startswith('image:'):
                file, _, alt = line[6:].partition('|')
                images.append((Path(file.strip()).expanduser(), alt.strip()))
            else:
                lines.append(line)
        text = '\n'.join(lines).strip()
        if text:
            posts.append({'text': text, 'images': images})
    return posts


def check(posts, platforms):
    problems = []
    for n, post in enumerate(posts, 1):
        for platform in platforms:
            if len(post['text']) > LIMITS[platform]:
                problems.append(f"post {n}: {len(post['text'])} characters, {platform} allows {LIMITS[platform]}")
        if len(post['images']) > 4:
            problems.append(f"post {n}: {len(post['images'])} pictures, the limit is 4")
        for file, _ in post['images']:
            if not file.exists():
                problems.append(f"post {n}: no such picture {file}")
        if post['images'] and 'threads' in platforms and 'bluesky' not in platforms:
            problems.append(f"post {n}: Threads takes pictures from Bluesky's copies, so include bluesky")
    return problems


def bluesky(poster, posts):
    from atproto import models
    client = poster.clients['bluesky']
    did = client.me.did
    root = parent = None
    for post in posts:
        embed, urls = None, []
        if post['images']:
            images = []
            for file, alt in post['images']:
                width, height = poster._get_image_size(str(file))
                blob = client.upload_blob(poster._resize_image(str(file), max_size_kb=900)).blob
                images.append(models.AppBskyEmbedImages.Image(
                    alt=alt, image=blob,
                    aspect_ratio=models.AppBskyEmbedDefs.AspectRatio(width=width, height=height)))
                urls.append(f"https://cdn.bsky.app/img/feed_fullsize/plain/{did}/{blob.cid}@jpeg")
            embed = models.AppBskyEmbedImages.Main(images=images)
        reply = None
        if parent:
            reply = models.AppBskyFeedPost.ReplyRef(root=root, parent=parent)
        sent = client.send_post(text=post['text'], facets=poster._facets(post['text']),
                                embed=embed, reply_to=reply)
        ref = models.create_strong_ref(sent)
        root = root or ref
        parent = ref
        post['public_urls'] = urls
        print(f"  bluesky: {sent.uri}")
    handle = client.me.handle
    first = root.uri.rsplit('/', 1)[-1]
    return f"https://bsky.app/profile/{handle}/post/{first}"


def mastodon(poster, posts):
    client = poster.clients['mastodon']
    previous = first = None
    for post in posts:
        media = []
        for file, alt in post['images']:
            mime = mimetypes.guess_type(str(file))[0] or 'image/jpeg'
            data = poster._resize_image(str(file), max_size_kb=900)
            media.append(client.media_post(data, mime_type=mime, description=alt)['id'])
        status = client.status_post(post['text'], in_reply_to_id=previous, media_ids=media or None)
        previous = status['id']
        first = first or status['url']
        print(f"  mastodon: {status['url']}")
    return first


def threads(poster, posts):
    user_id = poster.clients['threads']['user_id']
    call = poster._threads_call

    def ready(container):
        for _ in range(30):
            state = call('GET', container, fields='status,error_message')
            if state.get('status') == 'FINISHED':
                return container
            if state.get('status') in ('ERROR', 'EXPIRED'):
                raise RuntimeError(f"Threads container {state['status']}: {state.get('error_message')}")
            time.sleep(2)
        raise RuntimeError("Threads container never finished")

    previous = first = None
    for post in posts:
        text, topic = poster._threads_topic(post['text'])
        fields = {'text': text}
        if topic:
            fields['topic_tag'] = topic
        if previous:
            fields['reply_to_id'] = previous
        urls = list(zip(post.get('public_urls', []), (alt for _, alt in post['images'])))
        if len(urls) == 1:
            fields.update(media_type='IMAGE', image_url=urls[0][0], alt_text=urls[0][1])
        elif urls:
            children = [ready(call('POST', f"{user_id}/threads", media_type='IMAGE', image_url=u,
                                   is_carousel_item='true', alt_text=a)['id']) for u, a in urls]
            fields.update(media_type='CAROUSEL', children=','.join(children))
        else:
            fields['media_type'] = 'TEXT'
        container = ready(call('POST', f"{user_id}/threads", **fields)['id'])
        previous = call('POST', f"{user_id}/threads_publish", creation_id=container)['id']
        link = call('GET', previous, fields='permalink').get('permalink', previous)
        first = first or link
        print(f"  threads: {link}")
    return first


SENDERS = {'bluesky': bluesky, 'mastodon': mastodon, 'threads': threads}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('file')
    ap.add_argument('--platform', action='append', choices=list(SENDERS),
                    help='repeat for several; default all three')
    ap.add_argument('--confirm', action='store_true', help='send it; without this nothing leaves')
    args = ap.parse_args()
    platforms = [p for p in SENDERS if p in (args.platform or SENDERS)]

    posts = read_thread(args.file)
    for n, post in enumerate(posts, 1):
        print(f"--- {n}/{len(posts)} ({len(post['text'])} characters)\n{post['text']}")
        for file, alt in post['images']:
            print(f"[picture: {file} | alt: {alt}]")
    print(f"\nto: {', '.join(platforms)}")
    problems = check(posts, platforms)
    for p in problems:
        print(f"PROBLEM: {p}")
    if problems:
        return 1
    if not args.confirm:
        print("\nDRY RUN. Re-run with --confirm to post.")
        return 0

    from social_media import SocialMediaPoster
    poster = SocialMediaPoster()
    failed = 0
    for platform in platforms:
        print(f"{platform}:")
        try:
            print(f"{platform} thread: {SENDERS[platform](poster, posts)}")
        except Exception as e:
            failed += 1
            print(f"{platform}: FAILED {str(e)[:300]}")
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
