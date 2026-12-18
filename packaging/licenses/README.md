# Licences shipped in Lobster Roll.app

`packaging/build_lobster_roll.sh` copies this folder's texts, the repository's `LICENSE` and
`vendor/negpy/NOTICE.md` into `Lobster Roll.app/Contents/Resources/licenses/`.

| File in the app | Covers |
|---|---|
| `LICENSE` | Lobster Roll, DumbConvert and NegPy: GNU GPL version 3. |
| `NOTICE.md` | NegPy's third-party notices (`vendor/negpy/NOTICE.md`). |
| `LGPL-3.0.txt` | [python-gphoto2](https://github.com/jim-easterbrook/python-gphoto2) 2.6.4 (LGPL-3.0-or-later), the Python binding for libgphoto2. The LGPL version 3 adds permissions to the GPL version 3 in `LICENSE`. Copied from the wheel's `gphoto2-2.6.4.dist-info/licenses/LICENSE.txt`. |
| `LGPL-2.1.txt` | [libgphoto2](https://github.com/gphoto/libgphoto2) 2.5.34 and its camera and port drivers (`camlibs`, `iolibs`), libgphoto2_port, [libusb](https://libusb.info) 1.0, libltdl (GNU Libtool), libexif and libintl (GNU gettext), all LGPL-2.1-or-later. They come prebuilt inside the python-gphoto2 wheel (`gphoto2/.dylibs/`). The text is <https://www.gnu.org/licenses/old-licenses/lgpl-2.1.txt>. |

The LGPL libraries are shipped as separate, unmodified shared libraries (`.dylib` and `.so`), so a
user can replace them. Their source code is at the links above, at the versions named.
