# Copyright 2026 Alexander Weber
# Distributed under the terms of the GNU Lesser General Public License v2.1 or later
EAPI=8

DESCRIPTION="Config-driven bwrap and pasta/nftables sandbox launcher"
HOMEPAGE="https://gitlab.com/bell07/bwrap-sandbox"

SRC_URI="https://gitlab.com/bell07/bwrap-sandbox/-/archive/v${PV}/${PN}-v${PV}.tar.gz -> ${P}.tar.gz"
S="${WORKDIR}/${PN}-v${PV}"

LICENSE="LGPL-2.1+"
SLOT="0"
KEYWORDS="~amd64"

RDEPEND="
	net-misc/passt
	net-firewall/nftables
	sys-apps/bubblewrap
	dev-lang/python"
BDEPEND="${RDEPEND}"

DOCS=( README.md SPECIFICATION.md AGENTS.md )

# src_compile is intentionally a no-op.
# Without this, Portage's 'src_compile' default handler calls 'emake'
# (the Makefile default target) which runs 'make install' without
# PREFIX/DESTDIR, causing 'ACCESS DENIED' because /usr/local/bin
# is not writable. Emaking with PREFIX=/usr DESTDIR="${D}" install
# from src_install works correctly.
src_compile() { :; }

src_install() {
	emake PREFIX=/usr DESTDIR="${D}" install
	einstalldocs
}