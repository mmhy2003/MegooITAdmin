from app.processes.labels import label_of

ID = "0123456789abcdef" * 4  # 64 hex characters


def test_a_docker_scope_is_a_container_named_by_its_known_name():
    assert label_of(f"/system.slice/docker-{ID}.scope", {ID: "web"}) == {"kind": "container", "name": "web"}


def test_an_unknown_container_is_named_by_its_first_12_characters():
    assert label_of(f"/system.slice/docker-{ID}.scope", {}) == {"kind": "container", "name": ID[:12]}


def test_a_cgroup_v1_docker_path_is_a_container():
    assert label_of(f"/docker/{ID}", {}) == {"kind": "container", "name": ID[:12]}


def test_a_podman_scope_is_a_container():
    assert label_of(f"/machine.slice/libpod-{ID}.scope", {}) == {"kind": "container", "name": ID[:12]}


def test_a_containerd_scope_under_kubepods_is_a_container():
    cgroup = (
        "/kubepods.slice/kubepods-burstable.slice/kubepods-burstable-pod1.slice"
        f"/cri-containerd-{ID}.scope"
    )
    assert label_of(cgroup, {}) == {"kind": "container", "name": ID[:12]}


def test_a_crio_path_is_a_container():
    assert label_of(f"/kubepods/burstable/pod1/crio-{ID}", {}) == {"kind": "container", "name": ID[:12]}


def test_a_service_is_a_unit():
    assert label_of("/system.slice/nginx.service", {}) == {"kind": "unit", "name": "nginx.service"}


def test_a_session_scope_is_a_unit():
    cgroup = "/user.slice/user-1000.slice/session-3.scope"
    assert label_of(cgroup, {}) == {"kind": "unit", "name": "session-3.scope"}


def test_the_docker_service_itself_is_a_unit():
    assert label_of("/system.slice/docker.service", {}) == {"kind": "unit", "name": "docker.service"}


def test_the_deepest_unit_wins():
    assert label_of("/system.slice/foo.service/bar.scope", {}) == {"kind": "unit", "name": "bar.scope"}


def test_the_root_and_an_empty_cgroup_have_no_label():
    assert label_of("/", {}) is None
    assert label_of("", {}) is None
