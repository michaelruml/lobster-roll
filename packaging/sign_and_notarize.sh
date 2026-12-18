#!/bin/bash
# Sign "Lobster Roll.app" for release, after packaging/build_lobster_roll.sh.   Run:  ./packaging/sign_and_notarize.sh ["dist/Lobster Roll.app"]
# Picks its path itself (docs/RELEASING.md):
#  - a Developer ID Application identity AND the notary profile found: re-signs every binary inside-out under
#    the hardened runtime, checks the signed app still starts, notarises, staples and re-zips it;
#  - either missing: keeps the ad-hoc signature build_lobster_roll.sh applied, says what is missing and how
#    to set it up, and exits 0. A missing credential or a failed notarisation never fails the script.
# Always last: codesign --verify --deep --strict; the script exits non-zero only when that fails (or when
# there is no app to sign). The last line it prints is always one RESULT: line:
#   RESULT: developer-id-signed, notarised
#   RESULT: developer-id-signed, NOT notarised (<why>)
#   RESULT: ad-hoc signed (not for distribution)
# LOBSTER_ROLL_SIGN_IDENTITY   the identity to sign with (name or SHA-1, as security find-identity lists it);
#                              "-" keeps the ad-hoc signature on purpose. Default: the first
#                              "Developer ID Application: ..." identity in the keychain.
# LOBSTER_ROLL_NOTARY_PROFILE  the notarytool keychain profile. Default: lobster-roll-notary.
# Never creates or stores credentials. Sourcing the file only defines its functions (tests use them).

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ENTITLEMENTS="$ROOT/packaging/entitlements.plist"
DEFAULT_PROFILE=lobster-roll-notary
RESULT_ADHOC="ad-hoc signed (not for distribution)"
RESULT_NOTARISED="developer-id-signed, notarised"

# The one-time setup, printed when something is missing (the same steps as docs/RELEASING.md)
setup_steps() {
  cat <<EOF
One-time setup on this Mac (docs/RELEASING.md, "Developer ID setup"), then run this script again:
  1. Developer ID Application certificate (only the account holder can create it): Xcode > Settings >
     Accounts > the team > Manage Certificates... > + > Developer ID Application, or create it at
     developer.apple.com > Certificates and install it in the login keychain.
     Check:  security find-identity -v -p codesigning
  2. Notary profile: create an app-specific password at account.apple.com, then run
       xcrun notarytool store-credentials $1 --apple-id <Apple ID> --team-id <Team ID>
     and type the password when asked (it goes into the keychain; never on the command line or in the repo).
EOF
}

# The signing identity, or nothing. An "Apple Development" identity does not count: it cannot sign an app
# for distribution outside the App Store.
find_identity() {
  local listed
  listed=$(security find-identity -v -p codesigning 2>/dev/null)
  if [ -n "${LOBSTER_ROLL_SIGN_IDENTITY:-}" ]; then
    [ "$LOBSTER_ROLL_SIGN_IDENTITY" = "-" ] && return 0
    # set by hand: use it if the keychain has it (by name or SHA-1)
    if grep -qF "$LOBSTER_ROLL_SIGN_IDENTITY" <<<"$listed"; then
      echo "$LOBSTER_ROLL_SIGN_IDENTITY"
    fi
    return 0
  fi
  sed -n 's/^ *[0-9]*) [0-9A-F]* "\(Developer ID Application: .*\)"$/\1/p' <<<"$listed" | head -n 1
}

# 0 when the notarytool profile exists; read-only (lists past submissions)
profile_exists() {
  xcrun notarytool history --keychain-profile "$1" >/dev/null 2>&1
}

is_macho() {
  case $(xxd -p -l 4 "$1" 2>/dev/null) in
    cffaedfe|cafebabe|feedfacf|bebafeca) return 0 ;;
    *) return 1 ;;
  esac
}

# What to sign, inside-out: every Mach-O file and every .framework in the bundle (symlinks left out),
# deepest first, so each is signed before whatever contains it. The app itself (and with it its main
# executable) is signed last, by sign_app.
sign_order() {
  local app=$1 main path
  main="$app/Contents/MacOS/$(/usr/libexec/PlistBuddy -c "Print :CFBundleExecutable" "$app/Contents/Info.plist")"
  {
    find "$app/Contents" -type f -print | while IFS= read -r path; do
      [ "$path" != "$main" ] && is_macho "$path" && echo "$path"
    done
    find "$app/Contents" -type d -name "*.framework" -print
  } | awk -F/ '{ print NF "\t" $0 }' | sort -t "$(printf '\t')" -k1,1nr -k2 | cut -f2-
}

# Re-sign the whole bundle under the hardened runtime. No --deep: the hardened runtime needs inside-out.
sign_app() {
  local app=$1 identity=$2 path count=0
  local flags=(--force --options runtime --timestamp --entitlements "$ENTITLEMENTS" --sign "$identity")
  while IFS= read -r path; do
    # once more on failure: the timestamp server now and then does not answer
    codesign "${flags[@]}" "$path" 2>/dev/null || codesign "${flags[@]}" "$path" || return 1
    count=$((count + 1))
  done < <(sign_order "$app")
  codesign "${flags[@]}" "$app" || return 1
  echo "Signed $count binaries and frameworks, then the app, with: $identity"
}

zip_app() {
  local app=$1 version zip
  version=$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$app/Contents/Info.plist")
  zip="$(dirname "$app")/Lobster-Roll-$version-macos-arm64.zip"
  rm -f "$zip"
  ditto -c -k --keepParent "$app" "$zip" && echo "Zip: $zip"
}

# Notarise, staple, check Gatekeeper's verdict and re-zip. Prints the result (without "RESULT: ").
notarise() {
  local app=$1 profile=$2 tmp out id status
  tmp=$(mktemp -d)
  ditto -c -k --keepParent "$app" "$tmp/Lobster Roll.zip"
  echo "Submitting to Apple's notary service (profile $profile); this usually takes a few minutes..." >&2
  out=$(xcrun notarytool submit "$tmp/Lobster Roll.zip" --keychain-profile "$profile" --wait 2>&1)
  rm -rf "$tmp"
  echo "$out" >&2
  id=$(sed -n 's/^ *id: *\([0-9a-f-]*\)$/\1/p' <<<"$out" | head -n 1)
  status=$(sed -n 's/^ *status: *\(.*\)$/\1/p' <<<"$out" | tail -n 1)
  if [ "$status" != "Accepted" ]; then
    if [ -n "$id" ]; then
      echo "Notarisation log (xcrun notarytool log $id --keychain-profile $profile):" >&2
      xcrun notarytool log "$id" --keychain-profile "$profile" >&2
    fi
    echo "developer-id-signed, NOT notarised (notarisation ${status:-did not finish}; see the log above)"
    return 0
  fi
  if ! xcrun stapler staple "$app" >&2 || ! xcrun stapler validate "$app" >&2; then
    echo "developer-id-signed, NOT notarised (accepted, but stapling the ticket failed; see above)"
    return 0
  fi
  spctl -a -vv -t exec "$app" >&2
  zip_app "$app" >&2
  echo "$RESULT_NOTARISED"
}

main() {
  local app=${1:-"$ROOT/dist/Lobster Roll.app"} identity profile missing=() result verify
  if [ ! -d "$app/Contents" ]; then
    echo "sign_and_notarize: $app not found; build it first with packaging/build_lobster_roll.sh" >&2
    exit 1
  fi
  profile=${LOBSTER_ROLL_NOTARY_PROFILE:-$DEFAULT_PROFILE}
  identity=$(find_identity)
  if [ "${LOBSTER_ROLL_SIGN_IDENTITY:-}" = "-" ]; then
    echo "LOBSTER_ROLL_SIGN_IDENTITY=-: keeping the ad-hoc signature from build_lobster_roll.sh on purpose."
    result=$RESULT_ADHOC
  elif [ -z "$identity" ]; then
    if [ -n "${LOBSTER_ROLL_SIGN_IDENTITY:-}" ]; then
      missing+=("the identity \"$LOBSTER_ROLL_SIGN_IDENTITY\" (LOBSTER_ROLL_SIGN_IDENTITY) is not in the keychain")
    else
      missing+=("no \"Developer ID Application\" identity in the keychain (an \"Apple Development\" one cannot sign for distribution)")
    fi
  fi
  if [ "${LOBSTER_ROLL_SIGN_IDENTITY:-}" != "-" ] && ! profile_exists "$profile"; then
    missing+=("no notarytool keychain profile \"$profile\"")
  fi

  if [ -n "${result:-}" ]; then
    :
  elif [ ${#missing[@]} -gt 0 ]; then
    echo "Keeping the ad-hoc signature from build_lobster_roll.sh. Missing for a Developer ID build:"
    printf '  - %s\n' "${missing[@]}"
    setup_steps "$profile"
    result=$RESULT_ADHOC
  else
    echo "Developer ID path: identity \"$identity\", notary profile \"$profile\""
    sign_app "$app" "$identity" || { echo "sign_and_notarize: signing failed (see above)" >&2; exit 1; }
    # The signed app must still start before it is worth notarising (docs/RELEASING.md, "Entitlements")
    if ! "$ROOT/.venv/bin/python" "$ROOT/packaging/check_bundle.py" "$app"; then
      result="developer-id-signed, NOT notarised (the signed app failed its bundle check; see docs/RELEASING.md, Entitlements)"
      zip_app "$app"
    else
      result=$(notarise "$app" "$profile")
      [ "$result" = "$RESULT_NOTARISED" ] || zip_app "$app"
    fi
  fi

  echo "codesign --verify --deep --strict --verbose=2 \"$app\""
  # --verbose=2 lists every nested file: all of it on failure, the verdict otherwise
  if ! verify=$(codesign --verify --deep --strict --verbose=2 "$app" 2>&1); then
    echo "$verify" >&2
    echo "sign_and_notarize: codesign --verify --deep --strict FAILED; the app is not usable as it is" >&2
    echo "RESULT: $result"
    exit 1
  fi
  tail -n 2 <<<"$verify"
  echo "RESULT: $result"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
