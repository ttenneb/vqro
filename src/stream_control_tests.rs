//! Deterministic control-poll / data-end interleavings through the production forwarder.
use super::*;
use crate::adapter::{Stream, StreamEnd};
use std::sync::atomic::{AtomicBool, Ordering};

#[tokio::test]
async fn admitted_error_between_control_poll_and_data_end_precedes_every_normal_end() {
    for ending in ["closed", "gap", "output_closed"] {
        let (a, b) = tokio::io::duplex(4096);
        let (read, write) = tokio::io::split(a);
        let (peer, _core_incoming) = Peer::spawn(read, write);
        let (read, write) = tokio::io::split(b);
        let (viewer, mut received) = Peer::spawn(read, write);
        let (output, mut data) = crate::queue::channel(256);
        let (errors, mut control) = crate::queue::channel(256);
        let retained_sender = errors.clone();
        let (input, _inputs) = crate::queue::channel(256);
        let (terminal, end) = tokio::sync::oneshot::channel();
        let polled_empty_control = Arc::new(AtomicBool::new(false));
        let polled = polled_empty_control.clone();
        control.before_next_recv(move || { polled.store(true, Ordering::SeqCst); });
        data.before_next_recv(move || {
            // The control branch was polled Pending in this SAME select. Inject
            // admission and termination before the data branch observes EOF/close.
            assert!(polled_empty_control.load(Ordering::SeqCst));
            errors.try_send(StreamOutput::Error(json!({"kind":"invalid","message":"admitted rejection"})), 64).unwrap();
            if ending == "output_closed" {
                output.try_send(StreamOutput::Closed(json!({"reason":"closed"})), 64).unwrap();
            } else {
                assert!(terminal.send(StreamEnd {
                    gap: ending == "gap", reason: json!({"reason":"closed"}), _permit: None,
                }).is_ok());
            }
            drop(errors);
            drop(output);
        });
        let stream = Stream { initial: "none", epoch: None, input, output: data, control: Some(control), terminal: Some(end) };
        tokio::time::timeout(std::time::Duration::from_secs(2),
            forward_stream(stream, peer.clone(), 42, std::future::pending())).await.unwrap();
        assert_eq!(retained_sender.try_send(StreamOutput::Error(json!({"kind":"invalid","message":"late"})), 64),
            Err(crate::queue::QueueError::Closed), "termination freezes further error admission");
        let Some(Incoming::Notification { method, params }) = tokio::time::timeout(std::time::Duration::from_secs(2), received.recv()).await.unwrap() else { panic!("error notification") };
        assert_eq!(method, "stream.error", "the admitted rejection must not disappear at {ending}");
        assert_eq!(params["error"]["message"], "admitted rejection");
        let Some(Incoming::Notification { method, .. }) = tokio::time::timeout(std::time::Duration::from_secs(2), received.recv()).await.unwrap() else { panic!("end notification") };
        assert_eq!(method, if ending == "gap" { "stream.gap" } else { "stream.closed" });
        viewer.close();
        peer.close();
    }
}
