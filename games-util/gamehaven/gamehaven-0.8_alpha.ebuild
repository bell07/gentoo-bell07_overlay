# Copyright 2026 Alexander Weber
# Distributed under the terms of the GNU General Public License v3 or later
EAPI=8

inherit cmake optfeature

DESCRIPTION="Fullscreen game library for TVs, handhelds, tablets and desktops"
HOMEPAGE="https://gitlab.com/bell07/gamehaven"

# The git tag of this version: 0.X_alpha -> v0.X-alpha. Gentoo spells
# pre-releases with an underscore, git with a dash.
MY_PV="${PV//_/-}"
MY_P="gamehaven-v${MY_PV}"

SRC_URI="https://gitlab.com/bell07/gamehaven/-/archive/v${MY_PV}/${MY_P}.tar.gz -> ${P}.tar.gz"

S="${WORKDIR}/${MY_P}"

LICENSE="GPL-3+"
SLOT="0"
KEYWORDS="~amd64 ~arm64"

IUSE="X alsa +curl dbus nls pipewire pulse sqlite test udev wayland"

# SDL2, SDL2_image, SDL2_ttf and nlohmann-json are always needed.
RDEPEND="
	dev-cpp/nlohmann_json
	media-libs/libsdl2
	media-libs/sdl2-image
	media-libs/sdl2-ttf
	X? ( x11-libs/libX11 x11-libs/libXext )
	alsa? ( media-libs/alsa-lib )
	curl? ( net-misc/curl )
	dbus? ( sys-apps/dbus )
	pipewire? ( media-video/pipewire )
	pulse? ( media-libs/libpulse )
	sqlite? ( dev-db/sqlite )
	udev? ( virtual/libudev )
	wayland? ( dev-libs/wayland )
"
DEPEND="${RDEPEND}"
BDEPEND="
	dev-build/cmake
	nls? ( sys-devel/gettext )
	wayland? ( dev-util/wayland-scanner )
	test? ( dev-lang/python )
"

RESTRICT="!test? ( test )"

DOCS=( README.md AGENTS.md SPECIFICATION.md DESIGN.md )

src_configure() {
	local mycmakeargs=(
		-DGAMEHAVEN_WITH_ALSA=$(usex alsa)
		-DGAMEHAVEN_WITH_CURL=$(usex curl)
		-DGAMEHAVEN_WITH_DBUS=$(usex dbus)
		-DGAMEHAVEN_WITH_NLS=$(usex nls)
		-DGAMEHAVEN_WITH_PIPEWIRE=$(usex pipewire)
		-DGAMEHAVEN_WITH_PULSE=$(usex pulse)
		-DGAMEHAVEN_WITH_SQLITE3=$(usex sqlite)
		-DGAMEHAVEN_WITH_UDEV=$(usex udev)
		-DGAMEHAVEN_WITH_WAYLAND=$(usex wayland)
		-DGAMEHAVEN_WITH_X11=$(usex X)
		-DGAMEHAVEN_BUILD_TESTS=$(usex test)
	)
	cmake_src_configure
}

pkg_postinst() {
	if use dbus; then
		optfeature \
			"the in-game overlay, gamepad profiles and gamepad target (InputPlumber support)" \
			games-util/inputplumber
	fi
}
