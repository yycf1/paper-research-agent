import Gate from "./Gate";
import ResearchDemo from "./pages/ResearchDemo";

export default function App() {
  return new URLSearchParams(location.search).get("demo") === "research"
    ? <ResearchDemo />
    : <Gate />;
}
