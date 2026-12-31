# Copyright 2026 Alexander Weber
# Distributed under the terms of the GNU Lesser General Public License v2.1 or later
EAPI=8

PYTHON_COMPAT=( python3_{12..15} )

inherit python-single-r1

DESCRIPTION="Config-driven bwrap and pasta/nftables sandbox launcher"
HOMEPAGE="https://gitlab.com/bell07/bwrap-sandbox"

SRC_URI="https://gitlab.com/bell07/bwrap-sandbox/-/archive/v${PV}/${PN}-v${PV}.tar.gz -> ${P}.tar.gz"
S="${WORKDIR}/${PN}-v${PV}"

LICENSE="LGPL-2.1+"
SLOT="0"
KEYWORDS="~amd64"
REQUIRED_USE="${PYTHON_REQUIRED_USE}"

RDEPEND="
	${PYTHON_DEPS}
	net-misc/passt
	net-firewall/nftables
	sys-apps/bubblewrap
"
BDEPEND="${RDEPEND}"

DOCS=( README.md SPECIFICATION.md AGENTS.md )

# The Makefile's default target is 'install'; without a no-op src_compile,
# Portage would run 'emake' with PREFIX=/usr/local and DESTDIR unset.
src_compile() { :; }

src_install() {
	python_setup
	emake PREFIX=/usr DESTDIR="${D}" PYTHON="${PYTHON}" \
		PYTHON_SITEDIR="$(python_get_sitedir)" install
	python_optimize "${D}$(python_get_sitedir)/bwrap_sandbox"
	einstalldocs
}
