//go:build !dtr

package main

func bindBg(id int) {}

func syncPoint(id int, fn func()) { fn() }
