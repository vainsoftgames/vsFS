// Static Ubuntu replica service and portable read-only recovery client.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net"
	"os"
	"os/signal"
	"syscall"
	"time"
	"vsfs.local/peer/replica"
)

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, "vsfs-ha:", err)
		os.Exit(1)
	}
}
func run(args []string) error {
	const usage = "commands: keygen KEY | id KEY | sync SERVER.json | serve SERVER.json | enroll CLIENT.json | watch CLIENT.json | list CLIENT.json | status CLIENT.json | get CLIENT.json RELATIVE-PATH NEW-LOCAL-FILE"
	if len(args) < 2 || (args[0] == "get" && len(args) != 4) || (args[0] != "get" && len(args) != 2) {
		return errors.New(usage)
	}
	op, file := args[0], args[1]
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	switch op {
	case "keygen", "id":
		cert, e := replica.Key(file, op == "keygen")
		if e != nil {
			return e
		}
		fmt.Println(replica.ID(cert))
		return nil
	case "serve", "sync":
		var cfg replica.ServerConfig
		if err := replica.LoadConfig(file, &cfg); err != nil {
			return err
		}
		store, e := replica.Open(cfg)
		if e != nil {
			return e
		}
		defer store.Close()
		sync := func() error {
			if err := store.Refresh(ctx); err != nil {
				return err
			}
			n, bytes, at := store.Status()
			log.Printf("Verified %d files, %d stored bytes, snapshot %d", n, bytes, at)
			return nil
		}
		if op == "sync" {
			return sync()
		}
		ln, e := net.Listen("tcp4", cfg.Listen)
		if e != nil {
			return e
		}
		defer ln.Close()
		// HTTP serves the last committed generation while the next copy waits
		// for a disconnected CIFS mount or a very large transfer.
		done := make(chan error, 1)
		go func() { done <- store.Serve(ctx, ln); cancel() }()
		for ctx.Err() == nil {
			if e = sync(); e != nil {
				log.Printf("Keeping previous replica. %v", e)
			}
			select {
			case <-ctx.Done():
			case <-time.After(time.Duration(cfg.PollSeconds) * time.Second):
			}
		}
		return <-done
	case "get", "enroll", "watch", "list", "status":
		var cfg replica.ClientConfig
		if e := replica.LoadConfig(file, &cfg); e != nil {
			return e
		}
		a, e := replica.OpenClient(cfg)
		if e != nil {
			return e
		}
		defer a.Client.Close()
		switch op {
		case "enroll", "watch":
			for {
				n, err := a.Enroll()
				if err == nil {
					log.Printf("Approved %d files", n)
				} else if op == "enroll" {
					return err
				} else {
					log.Printf("Keeping previous authorizations. %v", err)
				}
				if op == "enroll" {
					return nil
				}
				select {
				case <-ctx.Done():
					return nil
				case <-time.After(60 * time.Second):
				}
			}
		case "status":
			err := a.Client.Refresh()
			if e := json.NewEncoder(os.Stdout).Encode(a.Client.Stats()); e != nil {
				return e
			}
			return err
		case "list":
			grants, e := a.Grants()
			if e != nil {
				return e
			}
			return json.NewEncoder(os.Stdout).Encode(grants)
		case "get":
			return a.Export(args[2], args[3])
		}
	}
	return errors.New(usage)
}
