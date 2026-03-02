import { useNavigate } from "react-router-dom";

interface HeaderProps {
  title: string;
  backTo?: string;
  onBack?: () => void;
  rightAction?: React.ReactNode;
}

export function Header({ title, backTo, onBack, rightAction }: HeaderProps) {
  const navigate = useNavigate();

  const handleBack = () => {
    if (onBack) {
      onBack();
    } else if (backTo) {
      navigate(backTo);
    }
  };

  return (
    <header className="h-12 flex-shrink-0 flex items-center px-3 border-b border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 safe-area-top">
      {(backTo || onBack) && (
        <button
          onClick={handleBack}
          className="w-10 h-10 flex items-center justify-center -ml-1 rounded-lg hover:bg-gray-100 dark:hover:bg-gray-800"
          aria-label="Go back"
        >
          <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M15 19l-7-7 7-7" />
          </svg>
        </button>
      )}
      <h1 className="flex-1 text-base font-semibold truncate ml-1">{title}</h1>
      {rightAction && <div className="flex-shrink-0">{rightAction}</div>}
    </header>
  );
}
