# Unsplash

Search Unsplash photos from Wox and set the selected image as your desktop wallpaper.

# Install

Requires Wox 2.5.2 or later.

```
wpm install Unsplash
```

# Configure Unsplash Access Key

This plugin requires your own Unsplash Access Key.

1. Open https://unsplash.com/developers.
2. Sign in or create an Unsplash account.
3. Create a new application.
4. Open the application details page.
5. Copy the `Access Key`.
6. Open this plugin's settings in Wox and paste the key into `Unsplash Access Key`.

Keep the key private. Do not commit it to source control or share it in screenshots.

Unsplash apps start in Demo mode, which has a low hourly request limit. If searches return a rate limit message, wait for the limit to reset or follow Unsplash's production approval process.

# Usage

Type `unsplash` or `wallpaper` to browse **All categories**. Scroll past Latest and Popular to see 20 groups, including Mountains, Ocean, City nights, Minimalist, Abstract, and Black and white. Each group shows up to four photos in a single row. The same photo appears only once on the home screen.

Latest and Popular use Unsplash's `wallpapers` topic. Wox keeps their full result lists and the other 20 groups' previews in a local metadata cache. The cache contains descriptions, credits, and links for each photo. It excludes image files and your Access Key.

Opening the overview shows cached results immediately, even after Wox restarts. The next visit refreshes Latest and Popular once they are 30 minutes old. Each category preview refreshes after six hours. You can still browse cached photos while the plugin fetches updates or if a request fails. The plugin needs no scheduled or background running permission.

The overview fetches category previews in batches of up to four. To reserve 10 requests for manual use, it pauses those batches when Unsplash reports fewer than 14 requests remaining or returns HTTP 429. The pause lasts up to an hour and ends early if a later response shows enough quota. You can still search or open a category directly. Once the quota recovers, the next visit refreshes only missing or expired previews.

To see a full page from one group, open **Filters** (`Cmd+F` on macOS or `Ctrl+F` on Windows and Linux) and choose **Wallpaper category**. Select **All categories** to return to the overview. With Filters open, `Cmd+Shift+T` on macOS or `Ctrl+Shift+T` on Windows and Linux opens the category menu. With Filters closed, the same shortcut cycles through categories.

Use `unsplash search mountain`, `unsplash search ocean`, or another search term to search directly. The `search` command offers an editable keyword hint. Plain text after the trigger, such as `unsplash ocean`, does not search.

The 20 preset searches and custom keyword searches let you change orientation (`Ctrl+O`, or `Cmd+O` on macOS) and content filtering (`Ctrl+H`, or `Cmd+H` on macOS) for the current query. Plugin settings supply the defaults.

Other plugins and Wox AI Chat can call `search_photos` with `query` and optional `per_page`, `orientation`, and `content_filter`, then call `set_wallpaper` with a returned `photo_id` (the photo's `id`). Both tools require the configured Access Key. Searching returns Unsplash photo metadata; setting wallpaper downloads the photo, tracks the download, changes the wallpaper, and returns its local `path` without opening launcher UI.

Select a photo and run `Set as wallpaper`.

On macOS, selecting a wallpaper from a full-screen app switches to a regular desktop after the download. The app stays in full screen in its own Space. The plugin allows up to three seconds for the switch, then sets and verifies the wallpaper. If the switch fails, it stops and asks you to retry from the desktop. The non-interactive `set_wallpaper` tool never switches Spaces.

The plugin calls Unsplash download tracking before setting a wallpaper, as required by the Unsplash API guidelines.
