#!/usr/bin/env python3
"""Text plus several images to Mastodon, Threads and the Facebook Page.

social_media.post_image takes one image and only Bluesky and Mastodon. This
covers the case of a gallery already posted to Bluesky by hand: the images go
by public URL, which is what Threads and Facebook want, and Mastodon gets the
bytes. The URLs must serve JPEG or PNG: Bluesky's CDN answers with WebP, which
Threads and Facebook refuse, unless the URL ends in @jpeg. (2026-10-23: Threads
also failed to fetch PNGs from retrogamecoders.com, "media URI doesn't meet our
requirements", while Facebook took the same URLs; Bluesky's @jpeg URLs worked.)

    python3 post_images.py --text "..." --image URL "alt" --image URL "alt" \
        --platform mastodon --platform threads --platform facebook

Without --confirm it prints what it would post and stops.
"""
import argparse
import time

import requests

from social_media import SocialMediaPoster


def mastodon(poster, text, images):
    client = poster.clients['mastodon']
    ids = []
    for url, alt in images:
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        mime = response.headers.get('content-type', 'image/jpeg').split(';')[0]
        ids.append(client.media_post(response.content, mime_type=mime, description=alt)['id'])
    return client.status_post(text, media_ids=ids)['url']


def threads(poster, text, images):
    user_id = poster.clients['threads']['user_id']
    call = poster._threads_call

    def ready(container):
        for _ in range(30):
            state = call('GET', container, fields='status,error_message')
            if state.get('status') == 'FINISHED':
                return
            if state.get('status') in ('ERROR', 'EXPIRED'):
                raise RuntimeError(f"Threads container {state['status']}: {state.get('error_message')}")
            time.sleep(2)
        raise RuntimeError("Threads container never finished")

    children = []
    for url, alt in images:
        child = call('POST', f"{user_id}/threads", media_type='IMAGE', image_url=url,
                     is_carousel_item='true', alt_text=alt)['id']
        ready(child)
        children.append(child)
    if len(children) == 1:
        raise RuntimeError("a carousel needs at least two images")
    carousel = call('POST', f"{user_id}/threads", media_type='CAROUSEL',
                    children=','.join(children), text=text)['id']
    ready(carousel)
    post = call('POST', f"{user_id}/threads_publish", creation_id=carousel)['id']
    return call('GET', post, fields='permalink').get('permalink', post)


def facebook(poster, text, images):
    client = poster.clients['facebook']
    base = f"https://graph.facebook.com/v21.0/{client['page_id']}"

    def post(path, data):
        data['access_token'] = client['token']
        response = requests.post(f"{base}/{path}", data=data, timeout=60)
        if response.status_code != 200:
            raise RuntimeError(f"Facebook HTTP {response.status_code}: {response.text[:300]}")
        return response.json()

    fields = {'message': text}
    for n, (url, alt) in enumerate(images):
        photo = post('photos', {'url': url, 'published': 'false', 'alt_text_custom': alt})
        fields[f'attached_media[{n}]'] = '{"media_fbid":"%s"}' % photo['id']
    return f"https://www.facebook.com/{post('feed', fields)['id']}"


SENDERS = {'mastodon': mastodon, 'threads': threads, 'facebook': facebook}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--text', required=True)
    ap.add_argument('--image', nargs=2, action='append', required=True, metavar=('URL', 'ALT'))
    ap.add_argument('--platform', action='append', choices=sorted(SENDERS), required=True)
    ap.add_argument('--confirm', action='store_true')
    args = ap.parse_args()

    print(f"text ({len(args.text)} chars): {args.text!r}")
    for url, alt in args.image:
        print(f"image: {url}\n  alt: {alt!r}")
    print(f"to: {', '.join(args.platform)}")
    if not args.confirm:
        print("\nDRY RUN. Re-run with --confirm to post.")
        return

    poster = SocialMediaPoster()
    for name in args.platform:
        try:
            print(f"{name}: {SENDERS[name](poster, args.text, args.image)}")
        except Exception as e:
            print(f"{name}: FAILED {e}")


if __name__ == '__main__':
    main()
