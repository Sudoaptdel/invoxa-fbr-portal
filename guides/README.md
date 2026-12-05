# Guides — video posts

Two kinds of guide live in `/guides/`:

| Kind | Where the content lives | Template |
| --- | --- | --- |
| Normal article | `guides.Post` row (Django admin) | `templates/guides/detail.html` |
| **Video guide** | `guides/video_posts.py` (code, version-controlled) | `templates/guides/video_detail.html` |

Video posts are code rather than a database row because a row would have to be
re-created by hand on every environment and the plain-text `Post.content` field
cannot carry a player, chapters, step cards, FAQs and structured data. Both
kinds share the URL `guides:detail` (`/guides/<slug>/`), the guides list page
and the sitemap — `guides/views.py` checks the data module first and falls back
to the database, and `seo/sitemaps.py::GuideSitemap` merges both sources.

Live video post: **`/guides/how-to-create-invoice-add-customers-products/`**

## Editing the post's words

Everything — title, H1 highlight phrase, intro, chapters, step cards, tips,
FAQs, transcript, dates, image file names — is one `VideoPost(...)` block in
`guides/video_posts.py`. The page, the cards on `/guides/`, the sitemap and all
JSON-LD are generated from it, so an edit in that block is the only edit needed.
The template contains no copy.

Two fields are load-bearing:

* `accent_phrase` must be an **exact substring** of `title` (it is the part of
  the H1 that gets the brand gradient). `guides/test_video_guides.py` asserts it.
* `published_at` drives the visible "Updated" date, the sitemap `lastmod` and
  every structured-data date. A future date hides the post everywhere, exactly
  like an unpublished `Post`.

### Adding another video post

1. Copy the `_CREATE_INVOICE_POST` block, give it a new `slug`, its own
   `drive_file_id` (or `self_src`) and your copy.
2. Append the new constant to `VIDEO_POSTS` at the bottom of the file.
3. Add its poster to `static/img/guides/` (see "Thumbnails" below).

No URL, model, migration or sitemap change is required.

## Switching the player to a self-hosted mp4

The site has one switch for every video player:

```python
# guides/video_posts.py
VIDEO_SOURCE = "drive"   # "drive" | "self"
SELF_SRC = "/media/videos/invoxa-guide.mp4"
```

`"drive"` embeds `https://drive.google.com/file/d/<id>/preview`. `"self"`
renders a native `<video>` with the site's own control bar (play/pause, seek,
0.75x–2x speed, fullscreen) pointing at `SELF_SRC`. Nothing else changes: the
poster, the copy, the FAQ and the JSON-LD are identical, and the structured data
adds `VideoObject.contentUrl` plus an `og:video` tag automatically. Chapter
links seek the video when the source is `"self"` and scroll to the matching
article section when it is `"drive"`.

Never scrape or hot-link Drive's direct download URL — it is rate-limited,
breaks without notice and is against Google's terms.

### 1. Upload

Put the file where `SELF_SRC` points, i.e. `MEDIA_ROOT`:

```
mkdir -p /home/hashmi/Invoxa/media/videos
# copy invoxa-guide.mp4 into it, then:
chown -R www-data:www-data /home/hashmi/Invoxa/media && chmod -R u+rwX,go+r /home/hashmi/Invoxa/media
```

`media/` is git-ignored on purpose; deploy the mp4 with scp/rsync (or an admin
upload), not with a commit.

### 2. Re-encode for instant playback

`+faststart` moves the moov atom to the front of the file, which is what lets
the browser start playing before the download finishes. Without it, playback
waits for the whole file.

```sh
ffmpeg -i input.mp4 -c:v libx264 -crf 23 -preset slow -c:a aac -b:a 128k \
  -movflags +faststart invoxa-guide.mp4
```

`-crf 23` is a good screen-recording default (raise to 26 for a smaller file,
lower to 20 for sharper text). Keep it H.264 + AAC in an MP4: that is the one
combination every browser and phone plays natively.

### 3. Nginx must serve byte ranges

The player's seek bar works only if the server answers `Range` requests. The
`location /media/` block in `deploy/nginx-Invoxa.conf` already does: Nginx adds
`Accept-Ranges: bytes` for static files on its own, `video/mp4` is deliberately
absent from `gzip_types` (gzipping would kill the ranges), and the block caches
publicly for 30 days. **So no config change is required to go live.**

Verify it after uploading:

```sh
curl -sI -H 'Range: bytes=0-1023' https://invoxa.codinglayers.tech/media/videos/invoxa-guide.mp4 \
  | grep -Ei 'HTTP/|Accept-Ranges|Content-Range|Cache-Control'   # expect 206 + bytes 0-1023/*
```

Optional, for a long-lived tutorial: a dedicated block that caches the mp4 for a
year and enables `ngx_http_mp4_module` pseudo-streaming (it also lets a viewer
jump to an offset that is not a keyframe by starting from the previous one). Put
it inside the `server` block, **above** `location /media/`:

```nginx
    # Tutorial videos: never gzipped (gzip breaks range requests).
    location ~* \.mp4$ {
        alias /home/hashmi/Invoxa/media/;   # keep in sync with MEDIA_ROOT
        mp4;
        mp4_buffer_size 1m;
        mp4_max_buffer_size 5m;
        gzip off;
        add_header Accept-Ranges bytes always;
        add_header Cache-Control "public, max-age=31536000, immutable" always;
        add_header Strict-Transport-Security "max-age=31536000; includeSubDomains; preload" always;
        add_header X-Content-Type-Options "nosniff" always;
        add_header X-Frame-Options "DENY" always;
        add_header Referrer-Policy "strict-origin-when-cross-origin" always;
        add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;
    }
```

(Nginx drops inherited `add_header` directives as soon as a location declares
its own — hence the repeated security headers, same as the other blocks in that
file.) Then:

```sh
sudo nginx -t && sudo systemctl reload nginx
```

`mp4;` requires `--with-http_mp4_module` (included in the standard nginx
package); drop those three lines if your build lacks it.

### 4. Flip the switch and deploy

```python
VIDEO_SOURCE = "self"
```

```sh
python manage.py collectstatic --noinput && sudo systemctl restart invoxa
```

## Thumbnails / poster art

`static/img/guides/` holds the 1280x720 poster (also
`VideoObject.thumbnailUrl`) and the 1200x630 `og:image`, each as WebP + PNG.
They are generated, not hand-drawn:

* design source: `tools/thumbnails/video-guide-poster.html` (site colours,
  Inter/Segoe stack, 3D invoice mockup; sized in `vw` so one file renders both
  sizes)
* renderer: `python tools/render_guide_poster.py` — drives headless Chrome and
  converts the PNGs to WebP with Pillow

Re-run the renderer after any design change. The poster target is loaded with
`#noplay`, which hides the baked-in play circle so it does not duplicate the
player's own button; the OG target keeps it. If you later have the mp4 and would
rather use a real frame: `ffmpeg -ss 00:00:42 -i invoxa-guide.mp4 -frames:v 1
poster.png`, then keep the branded overlay by editing the HTML source.

The poster is the page's LCP element, so it is served with `width`/`height`
(no layout shift) and `fetchpriority="high"`, while the player itself stays a
facade: no Drive iframe exists in the HTML — it is created on click, and
preconnected/warmed on hover or idle.

## After deploying

1. Google Search Console → URL Inspection → paste the new URL → **Request
   Indexing** (also resubmit `https://invoxa.codinglayers.tech/sitemap.xml`).
2. Validate the rich results: <https://search.google.com/test/rich-results> with
   the live URL — it should report Video, Article, Breadcrumb, HowTo and FAQ.
3. Check the video itself appears in YouTube/Google video search once indexed;
   `VideoObject.thumbnailUrl` and `uploadDate` are what it reads.

## Tests

```sh
python manage.py test guides seo
```

`guides/test_video_guides.py` covers the facade (no iframe in the HTML), the
`"self"` branch (`<video>`, `og:video`, `contentUrl`), every SEO tag, JSON-LD
parsing plus FAQ/step parity between the visible page and the structured data,
and that a hidden or future-dated video post disappears from the page, the list
and the sitemap alike.
