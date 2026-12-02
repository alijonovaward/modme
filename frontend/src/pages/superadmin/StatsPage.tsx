import { useEffect, useState, type ReactNode } from "react";
import {
  getStatsOverview,
  listGroups,
  listStaffUsers,
  listStudents,
  listSubjects,
} from "../../api/endpoints";
import {
  Button,
  Card,
  Combobox,
  ErrorMessage,
  extractErrorMessage,
  Label,
  Modal,
  PrivacyToggle,
  StatTile,
  usePrivacyMode,
} from "../../components/ui";
import type { GroupListItem, StatsOverview, Subject, User } from "../../types";
import { Layout } from "../../components/Layout";

function formatSom(amount: number): string {
  return `${amount.toLocaleString("uz-UZ")} so'm`;
}

function StatSection({
  title,
  description,
  children,
}: {
  title: string;
  description: string;
  children: ReactNode;
}) {
  return (
    <div className="rounded-2xl border border-slate-200/80 bg-slate-50/60 p-4 dark:border-slate-800 dark:bg-slate-900/40">
      <div className="mb-3">
        <h3 className="text-sm font-bold tracking-tight text-slate-900 dark:text-slate-100">{title}</h3>
        <p className="text-xs text-slate-500 dark:text-slate-400">{description}</p>
      </div>
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">{children}</div>
    </div>
  );
}

const DEFAULT_FILTERS = {
  subjectId: "",
  groupId: "",
  teacherId: "",
  studentId: "",
};

export function StatsPage() {
  const [stats, setStats] = useState<StatsOverview | null>(null);
  const [groups, setGroups] = useState<GroupListItem[]>([]);
  const [teachers, setTeachers] = useState<User[]>([]);
  const [students, setStudents] = useState<User[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);

  const [isModalOpen, setIsModalOpen] = useState(false);

  const [subjectId, setSubjectId] = useState("");
  const [groupId, setGroupId] = useState("");
  const [teacherId, setTeacherId] = useState("");
  const [studentId, setStudentId] = useState("");

  const [appliedFilters, setAppliedFilters] = useState(DEFAULT_FILTERS);

  const load = async (filters: typeof appliedFilters) => {
    setIsLoading(true);
    try {
      const data = await getStatsOverview({
        group_id: filters.groupId ? Number(filters.groupId) : undefined,
        teacher_id: filters.teacherId ? Number(filters.teacherId) : undefined,
        student_id: filters.studentId ? Number(filters.studentId) : undefined,
      });
      setStats(data);
    } catch (err) {
      setError(extractErrorMessage(err));
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    load(appliedFilters);
    listGroups().then(setGroups).catch(() => undefined);
    listStaffUsers("teacher").then(setTeachers).catch(() => undefined);
    listStudents().then(setStudents).catch(() => undefined);
    listSubjects().then(setSubjects).catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openModal = () => {
    setSubjectId(appliedFilters.subjectId);
    setGroupId(appliedFilters.groupId);
    setTeacherId(appliedFilters.teacherId);
    setStudentId(appliedFilters.studentId);
    setIsModalOpen(true);
  };

  const applyFilters = () => {
    const next = { subjectId, groupId, teacherId, studentId };
    setAppliedFilters(next);
    setIsModalOpen(false);
    load(next);
  };

  const clearFilters = () => {
    setSubjectId("");
    setGroupId("");
    setTeacherId("");
    setStudentId("");
    setAppliedFilters(DEFAULT_FILTERS);
    setIsModalOpen(false);
    load(DEFAULT_FILTERS);
  };

  const filterTeacherOptions = subjectId
    ? teachers.filter((t) =>
        groups.some((g) => String(g.subject_id) === subjectId && g.teacher_id === t.id),
      )
    : teachers;

  const filterGroupOptions = groups.filter(
    (g) =>
      (!subjectId || String(g.subject_id) === subjectId) &&
      (!teacherId || String(g.teacher_id) === teacherId),
  );

  const activeCount = [appliedFilters.groupId, appliedFilters.teacherId, appliedFilters.studentId].filter(
    Boolean,
  ).length;

  const { isPrivate, togglePrivacy } = usePrivacyMode();

  return (
    <Layout>
      <Card
        title="Statistika"
        action={
          <div className="flex items-center gap-2">
            <PrivacyToggle isPrivate={isPrivate} onToggle={togglePrivacy} />
            <Button onClick={openModal}>
              Filterlar{activeCount > 0 ? ` (${activeCount})` : ""}
            </Button>
          </div>
        }
      >
        <ErrorMessage message={error} />
        {isLoading || !stats ? (
          <p className="text-sm text-slate-500 dark:text-slate-400">Yuklanmoqda...</p>
        ) : (
          <div className="space-y-6">
            <StatSection title="Markaz" description="Real to'plangan foyda va hali kutilayotgan ulush">
              <StatTile
                label="Markazda real qolgan pul"
                value={formatSom(stats.total_center_revenue)}
                color="violet"
                isPrivate={isPrivate}
              />
              <StatTile
                label="Markaz kutilayotgan ulushi"
                value={formatSom(stats.total_center_pending)}
                color="amber"
                isPrivate={isPrivate}
              />
            </StatSection>

            <StatSection title="O'quvchilar" description="Joriy real balans va hali to'lanmagan qarzlar">
              <StatTile
                label="Real balansi"
                value={formatSom(stats.total_student_balance)}
                color="indigo"
                isPrivate={isPrivate}
              />
              <StatTile
                label="Kutilayotgan qarzlar"
                value={formatSom(stats.total_student_pending)}
                color="amber"
                isPrivate={isPrivate}
              />
            </StatSection>

            <StatSection title="O'qituvchilar" description="Joriy balans va hali kutilayotgan komissiya">
              <StatTile
                label="Joriy balansi"
                value={formatSom(stats.total_teacher_balance)}
                color="indigo"
                isPrivate={isPrivate}
              />
              <StatTile
                label="Kutayotgan komissiya"
                value={formatSom(stats.total_teacher_pending)}
                color="amber"
                isPrivate={isPrivate}
              />
            </StatSection>
          </div>
        )}
      </Card>

      {isModalOpen && (
        <Modal title="Filterlar" onClose={() => setIsModalOpen(false)}>
          <div className="space-y-4">
            <div>
              <Label>Fan</Label>
              <Combobox
                value={subjectId}
                onChange={(value) => {
                  setSubjectId(value);
                  setTeacherId("");
                  setGroupId("");
                }}
                placeholder="Barcha fanlar"
                options={[
                  { value: "", label: "Barcha fanlar" },
                  ...subjects.map((s) => ({ value: String(s.id), label: s.name })),
                ]}
              />
            </div>
            <div>
              <Label>O'qituvchi</Label>
              <Combobox
                value={teacherId}
                onChange={(value) => {
                  setTeacherId(value);
                  setGroupId("");
                }}
                placeholder="Barcha o'qituvchilar"
                options={[
                  { value: "", label: "Barcha o'qituvchilar" },
                  ...filterTeacherOptions.map((t) => ({ value: String(t.id), label: t.full_name })),
                ]}
              />
            </div>
            <div>
              <Label>Guruh</Label>
              <Combobox
                value={groupId}
                onChange={setGroupId}
                placeholder="Barcha guruhlar"
                options={[
                  { value: "", label: "Barcha guruhlar" },
                  ...filterGroupOptions.map((g) => ({ value: String(g.id), label: g.name })),
                ]}
              />
            </div>
            <div>
              <Label>O'quvchi</Label>
              <Combobox
                value={studentId}
                onChange={setStudentId}
                placeholder="Barcha o'quvchilar"
                options={[
                  { value: "", label: "Barcha o'quvchilar" },
                  ...students.map((s) => ({ value: String(s.id), label: s.full_name })),
                ]}
              />
            </div>
            <div className="flex gap-2">
              <Button className="flex-1" onClick={applyFilters}>
                Qo'llash
              </Button>
              <Button variant="secondary" onClick={clearFilters}>
                Tozalash
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </Layout>
  );
}
